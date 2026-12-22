"""Profile center: user-editable fields, encrypted sensitive values, and photo attachment."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.config import AppConfig
from backend.app.persistence.repositories import TaskRecord
from backend.app.vault.keyring_store import InMemoryKeyringStore

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def test_profile_center_upsert_sensitive_mask_and_photo_upload(tmp_path: Path) -> None:
    cfg = AppConfig(app_data_dir=tmp_path / "app-data")
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    app = create_app(runtime, allow_testserver_host=True)
    headers = {"Authorization": f"Bearer {runtime.session_token}"}

    with TestClient(app) as client:
        ok = client.post(
            "/api/v1/profile/fields",
            headers=headers,
            json={
                "field_key": "ethnicity",
                "entity_key": "self",
                "value": "汉族",
                "sensitivity": "public",
            },
        )
        assert ok.status_code == 201
        assert ok.json()["field_key"] == "ethnicity"
        assert ok.json()["status"] == "confirmed"

        sensitive = client.post(
            "/api/v1/profile/fields",
            headers=headers,
            json={
                "field_key": "id_number",
                "entity_key": "self",
                "value": "110101200001011234",
                "sensitivity": "secret",
            },
        )
        assert sensitive.status_code == 201

        bad_key = client.post(
            "/api/v1/profile/fields",
            headers=headers,
            json={"field_key": "../evil", "value": "x"},
        )
        assert bad_key.status_code == 422

        photo = client.post(
            "/api/v1/profile/photo",
            headers=headers,
            files={"file": ("avatar.png", PNG_BYTES, "image/png")},
        )
        assert photo.status_code == 201
        assert photo.json()["field_key"] == "photo"
        assert "vault_ref" not in photo.json()

        bad_photo = client.post(
            "/api/v1/profile/photo",
            headers=headers,
            files={"file": ("resume.pdf", b"%PDF-1.4 test", "application/pdf")},
        )
        assert bad_photo.status_code == 415

        listed = client.get("/api/v1/profile/fields", headers=headers)
        assert listed.status_code == 200
        by_key = {item["field_key"]: item for item in listed.json()["items"]}
        assert by_key["ethnicity"]["masked_value"] == "汉族"
        assert by_key["id_number"]["masked_value"] == "[SENSITIVE_MASKED]"
        assert by_key["photo"]["masked_value"] == "[SENSITIVE_MASKED]"
        assert "110101200001011234" not in listed.text

    task: TaskRecord = runtime.store.create_task(
        job_ref="job:profile-test",
        profile_fixture_ref="live:default",
        apply_url_ref="url:test",
        allowed_origin="https://cmhk.zhiye.com:443",
        form_type="standard",
        application_key="profile-test",
    )
    field_map = runtime._build_field_map_for_task(task)
    assert field_map is not None
    assert field_map["ethnicity"] == ("ethnicity", "live:ethnicity")
    assert field_map["证件号码"] == ("id_number", "live:id_number")
    assert field_map["学习形式"] == ("study_form", "live:study_form")
    assert field_map["证件照"][0] == "photo"
    photo_ref = field_map["证件照"][1]
    assert photo_ref.startswith("vault:attachment:")
    # Internal attachment refs must not be registered as sensitive canaries in AgentState.
    assert runtime.redaction.find_leaks(f'{{"attachment_ref":"{photo_ref}"}}') == []


def test_profile_family_member_fields_masked_and_deleted(tmp_path: Path) -> None:
    cfg = AppConfig(app_data_dir=tmp_path / "app-data")
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    app = create_app(runtime, allow_testserver_host=True)
    headers = {"Authorization": f"Bearer {runtime.session_token}"}

    with TestClient(app) as client:
        members = [
            ("family_1", "family_relation", "父亲", "public"),
            ("family_1", "family_name", "张建国", "private"),
            ("family_1", "family_employer", "某机械厂", "public"),
            ("family_1", "family_phone", "13800001234", "private"),
        ]
        for entity_key, field_key, value, sensitivity in members:
            res = client.post(
                "/api/v1/profile/fields",
                headers=headers,
                json={
                    "field_key": field_key,
                    "entity_key": entity_key,
                    "value": value,
                    "sensitivity": sensitivity,
                },
            )
            assert res.status_code == 201

        listed = client.get("/api/v1/profile/fields", headers=headers)
        assert listed.status_code == 200
        by_key = {
            (item["entity_key"], item["field_key"]): item
            for item in listed.json()["items"]
        }
        assert by_key[("family_1", "family_relation")]["masked_value"] == "父亲"
        assert by_key[("family_1", "family_employer")]["masked_value"] == "某机械厂"
        assert by_key[("family_1", "family_name")]["masked_value"] == "[SENSITIVE_MASKED]"
        assert by_key[("family_1", "family_phone")]["masked_value"] == "[SENSITIVE_MASKED]"
        assert "13800001234" not in listed.text
        assert "张建国" not in listed.text

        bad = client.delete("/api/v1/profile/entities/bad-entity", headers=headers)
        assert bad.status_code == 422
        bad_self = client.delete("/api/v1/profile/entities/self", headers=headers)
        assert bad_self.status_code == 422

        deleted = client.delete("/api/v1/profile/entities/family_1", headers=headers)
        assert deleted.status_code == 200
        assert deleted.json() == {"entity_key": "family_1", "deleted": 4}

        after = client.get("/api/v1/profile/fields", headers=headers)
        active = [
            item
            for item in after.json()["items"]
            if item["current_revision_id"] is not None
        ]
        assert active == []
        assert "13800001234" not in after.text
        assert "张建国" not in after.text


def test_profile_attachments_upload_list_delete_and_validation(tmp_path: Path) -> None:
    cfg = AppConfig(app_data_dir=tmp_path / "app-data")
    runtime = AppRuntime(
        config=cfg,
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    app = create_app(runtime, allow_testserver_host=True)
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    canary_text = b"CANARY-TRANSCRIPT-556677"

    with TestClient(app) as client:
        uploaded = client.post(
            "/api/v1/profile/attachments",
            headers=headers,
            files={"file": ("成绩单.txt", canary_text, "text/plain")},
            data={"category": "transcript"},
        )
        assert uploaded.status_code == 201
        body = uploaded.json()
        assert body["display_name"] == "成绩单.txt"
        assert body["mime"] == "text/plain"
        assert body["category"] == "transcript"
        assert body["size_bytes"] == len(canary_text)
        assert "vault_ref" not in body
        attachment_id = body["attachment_id"]

        listed = client.get("/api/v1/profile/attachments", headers=headers)
        assert listed.status_code == 200
        items = listed.json()["items"]
        assert len(items) == 1
        assert items[0]["attachment_id"] == attachment_id
        assert "vault_ref" not in listed.text
        assert "CANARY-TRANSCRIPT-556677" not in listed.text

        bad_category = client.post(
            "/api/v1/profile/attachments",
            headers=headers,
            files={"file": ("cert.pdf", b"%PDF-1.4 test", "application/pdf")},
            data={"category": "evil"},
        )
        assert bad_category.status_code == 422

        bad_mime = client.post(
            "/api/v1/profile/attachments",
            headers=headers,
            files={"file": ("page.html", b"<html></html>", "text/html")},
        )
        assert bad_mime.status_code == 415

        stored = runtime.vault.list_attachments(purpose_prefix="profile_attachment:")
        assert len(stored) == 1
        assert stored[0].purpose == "profile_attachment:transcript"
        decrypted_att, decrypted = runtime.vault.decrypt_attachment_bytes(stored[0].vault_ref)
        assert decrypted_att.id == attachment_id
        assert decrypted == canary_text
        for fpath in tmp_path.rglob("*"):
            if fpath.is_file():
                assert canary_text not in fpath.read_bytes(), f"attachment plaintext leaked in {fpath}"

        deleted = client.delete(
            f"/api/v1/profile/attachments/{attachment_id}", headers=headers
        )
        assert deleted.status_code == 200
        assert deleted.json() == {"attachment_id": attachment_id, "deleted": True}
        assert client.get("/api/v1/profile/attachments", headers=headers).json() == {
            "items": []
        }
        assert runtime.vault.list_attachments(purpose_prefix="profile_attachment:") == []
