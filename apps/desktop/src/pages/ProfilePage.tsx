import { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, App, AutoComplete, Button, Input, Skeleton, Space, Tag } from 'antd';
import { ReloadOutlined, SaveOutlined, UploadOutlined } from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import type { ProfileField, SensitivityLevel } from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { invalidateResumeQueries, useProfileFields } from '../api/hooks';
import { fieldLabel, groupLabel, isMaskedValue } from '../utils/display';

const GROUP_BASIC = '基本信息';
const GROUP_CONTACT = '联系方式';
const GROUP_EDUCATION = '教育背景';
const GROUP_PREFERENCE = '求职偏好';

const ETHNICITY_OPTIONS = [
  '汉族',
  '蒙古族',
  '回族',
  '藏族',
  '维吾尔族',
  '苗族',
  '彝族',
  '壮族',
  '布依族',
  '朝鲜族',
  '满族',
  '侗族',
  '瑶族',
  '白族',
  '土家族',
  '哈尼族',
  '哈萨克族',
  '傣族',
  '黎族',
  '其他',
];

type CatalogDef = {
  key: string;
  group: string;
  sensitivity?: SensitivityLevel;
  options?: string[];
  multiline?: boolean;
  placeholder?: string;
  photo?: boolean;
};

const PROFILE_CATALOG: CatalogDef[] = [
  { key: 'full_name', group: GROUP_BASIC },
  { key: 'gender', group: GROUP_BASIC, options: ['男', '女', '保密'] },
  { key: 'birth_date', group: GROUP_BASIC, placeholder: '例如 2003-08-11' },
  {
    key: 'id_type',
    group: GROUP_BASIC,
    options: ['身份证', '护照', '港澳居民来往内地通行证', '台湾居民来往大陆通行证', '其他'],
  },
  { key: 'id_number', group: GROUP_BASIC, sensitivity: 'secret' },
  { key: 'ethnicity', group: GROUP_BASIC, options: ETHNICITY_OPTIONS },
  {
    key: 'political_status',
    group: GROUP_BASIC,
    options: ['中共党员', '中共预备党员', '共青团员', '群众', '民主党派', '无党派人士'],
  },
  {
    key: 'marital_status',
    group: GROUP_BASIC,
    options: ['未婚', '已婚', '离异', '丧偶'],
  },
  { key: 'native_place', group: GROUP_BASIC, placeholder: '例如 广东汕头' },
  { key: 'birth_place', group: GROUP_BASIC, placeholder: '例如 广东广州' },
  { key: 'nationality', group: GROUP_BASIC, placeholder: '例如 中国' },
  { key: 'photo', group: GROUP_BASIC, sensitivity: 'secret', photo: true },
  { key: 'phone', group: GROUP_CONTACT, sensitivity: 'private' },
  { key: 'email', group: GROUP_CONTACT },
  { key: 'wechat', group: GROUP_CONTACT, sensitivity: 'private' },
  { key: 'emergency_contact_name', group: GROUP_CONTACT, sensitivity: 'private' },
  { key: 'emergency_contact_phone', group: GROUP_CONTACT, sensitivity: 'private' },
  { key: 'address', group: GROUP_CONTACT },
  { key: 'university', group: GROUP_EDUCATION },
  { key: 'major', group: GROUP_EDUCATION },
  {
    key: 'degree',
    group: GROUP_EDUCATION,
    options: ['大专', '本科', '硕士研究生', '博士研究生', 'MBA', '其他'],
  },
  { key: 'academic_degree', group: GROUP_EDUCATION, options: ['无', '学士', '硕士', '博士'] },
  {
    key: 'study_form',
    group: GROUP_EDUCATION,
    options: ['全日制', '非全日制', '自考', '成人教育', '网络教育', '其他'],
  },
  { key: 'graduation_date', group: GROUP_EDUCATION, placeholder: '例如 2028-06' },
  { key: 'preferred_city', group: GROUP_PREFERENCE, placeholder: '例如 深圳' },
  { key: 'available_date', group: GROUP_PREFERENCE, placeholder: '例如 2027-07' },
  { key: 'expected_salary', group: GROUP_PREFERENCE, placeholder: '例如 15-20' },
  { key: 'track', group: GROUP_PREFERENCE },
  { key: 'subtrack', group: GROUP_PREFERENCE },
  { key: 'summary', group: GROUP_PREFERENCE, multiline: true },
  { key: 'hobbies', group: GROUP_PREFERENCE, multiline: true },
  { key: 'offer_status', group: GROUP_PREFERENCE, placeholder: '例如 暂无 / 已有 1 个 offer' },
];

interface ProfileRowDef {
  key: string;
  field: ProfileField | null;
  field_key: string;
  entity_key: string;
  title: string;
  group: string;
  sensitivityDefault: SensitivityLevel;
  options?: string[];
  multiline?: boolean;
  placeholder?: string;
  isPhoto: boolean;
}

function buildRows(fields: ProfileField[]): ProfileRowDef[] {
  const used = new Set<string>();
  const rows: ProfileRowDef[] = [];
  for (const def of PROFILE_CATALOG) {
    const candidates = fields.filter((f) => f.field_key === def.key && !used.has(f.field_id));
    const existing = candidates.find((f) => f.entity_key === 'self') ?? candidates[0] ?? null;
    if (existing) used.add(existing.field_id);
    rows.push({
      key: existing?.field_id ?? `catalog:${def.key}`,
      field: existing,
      field_key: def.key,
      entity_key: existing?.entity_key ?? 'self',
      title: fieldLabel(def.key),
      group: def.group,
      sensitivityDefault: existing
        ? (existing.sensitivity as SensitivityLevel)
        : (def.sensitivity ?? 'public'),
      options: def.options,
      multiline: def.multiline,
      placeholder: def.placeholder,
      isPhoto: def.photo === true,
    });
  }
  for (const field of fields) {
    if (used.has(field.field_id)) continue;
    rows.push({
      key: field.field_id,
      field,
      field_key: field.field_key,
      entity_key: field.entity_key,
      title: fieldLabel(field.field_key),
      group: groupLabel(field.entity_key),
      sensitivityDefault: (field.sensitivity as SensitivityLevel) || 'public',
      isPhoto: false,
    });
  }
  return rows;
}

function initialValue(row: ProfileRowDef): string {
  if (row.isPhoto || !row.field) return '';
  if (row.sensitivityDefault !== 'public' || row.field.sensitivity !== 'public') return '';
  const masked = row.field.masked_value ?? '';
  if (!masked || isMaskedValue(masked)) return '';
  return masked;
}

function FieldEditor({
  row,
  value,
  onChange,
  photoBusy,
  onUploadPhoto,
}: {
  row: ProfileRowDef;
  value: string;
  onChange: (next: string) => void;
  photoBusy: boolean;
  onUploadPhoto: () => void;
}) {
  const inputId = `profile-field-${row.key}`;
  if (row.isPhoto) {
    return (
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, minHeight: 32 }}>
        <span>{row.field ? '已上传证件照（加密保存）' : '未上传'}</span>
        <Button size="small" icon={<UploadOutlined />} loading={photoBusy} onClick={onUploadPhoto}>
          {row.field ? '更换证件照' : '上传证件照'}
        </Button>
      </div>
    );
  }
  const placeholder =
    row.field && (row.sensitivityDefault !== 'public' || isMaskedValue(row.field.masked_value))
      ? '已加密保存，不显示；留空表示不修改'
      : (row.placeholder ?? '未填写');
  if (row.options) {
    return (
      <AutoComplete
        id={inputId}
        value={value}
        onChange={(next) => onChange(next)}
        options={row.options.map((item) => ({ value: item }))}
        placeholder={placeholder}
        style={{ width: '100%' }}
        filterOption={(input, option) =>
          (option?.value ?? '').toLowerCase().includes(input.toLowerCase())
        }
      />
    );
  }
  if (row.multiline) {
    return (
      <Input.TextArea
        id={inputId}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        autoSize={{ minRows: 2, maxRows: 5 }}
        maxLength={4000}
      />
    );
  }
  return (
    <Input
      id={inputId}
      value={value}
      onChange={(event) => onChange(event.target.value)}
      placeholder={placeholder}
      maxLength={4000}
    />
  );
}

export function ProfilePage() {
  const { message } = App.useApp();
  const fieldsQuery = useProfileFields();
  const qc = useQueryClient();
  const photoInputRef = useRef<HTMLInputElement | null>(null);
  const [values, setValues] = useState<Record<string, string>>({});
  const [baseline, setBaseline] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [photoError, setPhotoError] = useState<string | null>(null);
  const [photoUploading, setPhotoUploading] = useState(false);

  const fields = fieldsQuery.data?.items ?? [];
  const allRows = useMemo(() => buildRows(fields), [fields]);

  useEffect(() => {
    if (!fieldsQuery.data) return;
    const rows = buildRows(fieldsQuery.data.items);
    const next: Record<string, string> = {};
    for (const row of rows) next[row.key] = initialValue(row);
    setValues(next);
    setBaseline(next);
  }, [fieldsQuery.data]);

  const groups = useMemo(() => {
    const order = [GROUP_BASIC, GROUP_CONTACT, GROUP_EDUCATION, GROUP_PREFERENCE];
    const map = new Map<string, ProfileRowDef[]>();
    for (const row of allRows) {
      const list = map.get(row.group) ?? [];
      list.push(row);
      map.set(row.group, list);
    }
    const names = [
      ...order.filter((name) => map.has(name)),
      ...[...map.keys()].filter((name) => !order.includes(name)),
    ];
    return names.map((name) => ({ name, rows: map.get(name) ?? [] }));
  }, [allRows]);

  const filledCount = useMemo(
    () => allRows.filter((row) => row.isPhoto || Boolean(row.field?.masked_value)).length,
    [allRows],
  );

  const dirtyCount = useMemo(
    () =>
      allRows.filter(
        (row) =>
          !row.isPhoto &&
          (values[row.key] ?? '').trim() !== (baseline[row.key] ?? '').trim(),
      ).length,
    [allRows, values, baseline],
  );

  const handlePhotoPicked = async (file: File | undefined) => {
    setPhotoError(null);
    if (!file) return;
    if (!['image/png', 'image/jpeg'].includes(file.type)) {
      setPhotoError('只支持 PNG 或 JPG 图片');
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      setPhotoError('证件照不能超过 5MB');
      return;
    }
    setPhotoUploading(true);
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      const res = await getBridge().uploadProfilePhoto({
        fileName: file.name,
        mimeType: file.type,
        bytes,
      });
      if (res.ok) {
        message.success('证件照已加密保存');
        invalidateResumeQueries(qc);
        void fieldsQuery.refetch();
        return;
      }
      setPhotoError(describeApiError(new ApiClientError(res.status, res.error)));
    } catch (exc) {
      setPhotoError(describeApiError(exc));
    } finally {
      setPhotoUploading(false);
      if (photoInputRef.current) photoInputRef.current.value = '';
    }
  };

  const saveAll = async () => {
    if (saving) return;
    const changes: Array<{ row: ProfileRowDef; value: string }> = [];
    for (const row of allRows) {
      if (row.isPhoto) continue;
      const current = (values[row.key] ?? '').trim();
      const base = (baseline[row.key] ?? '').trim();
      if (current === base) continue;
      if (!current) {
        setErrorText(`「${row.title}」不能留空`);
        return;
      }
      changes.push({ row, value: current });
    }
    if (changes.length === 0) {
      message.info('没有需要保存的修改');
      return;
    }
    setSaving(true);
    setErrorText(null);
    try {
      for (const { row, value } of changes) {
        const res = row.field
          ? await getBridge().patchProfileField(row.field.field_id, {
              value,
              expected_revision: row.field.version,
              sensitivity: row.sensitivityDefault,
            })
          : await getBridge().upsertProfileField({
              field_key: row.field_key,
              entity_key: row.entity_key,
              value,
              sensitivity: row.sensitivityDefault,
            });
        if (!res.ok) {
          if (res.error.code === 'VERSION_CONFLICT') {
            setErrorText(
              `保存「${row.title}」时发现这条信息刚被其他窗口更新（版本冲突），已刷新最新内容，本次修改没有覆盖。`,
            );
            invalidateResumeQueries(qc);
            await fieldsQuery.refetch();
            return;
          }
          setErrorText(
            `保存「${row.title}」失败：${describeApiError(new ApiClientError(res.status, res.error))}`,
          );
          return;
        }
      }
      message.success(`已保存 ${changes.length} 项资料`);
      invalidateResumeQueries(qc);
      await fieldsQuery.refetch();
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      setSaving(false);
    }
  };

  return (
    <>
      <PageHeader
        title="个人档案"
        subtitle="个人资料中心：直接填写后点一次「保存全部修改」；填表时会自动使用，证件号码、证件照等私密资料会加密保存，已加密保存的内容不会显示明文。"
        actions={
          <Space>
            <Button
              icon={<ReloadOutlined />}
              onClick={() => void fieldsQuery.refetch()}
              loading={fieldsQuery.isFetching && !fieldsQuery.isLoading}
            >
              刷新
            </Button>
            <Button
              type="primary"
              icon={<SaveOutlined />}
              loading={saving}
              disabled={dirtyCount === 0}
              onClick={() => void saveAll()}
            >
              保存全部修改
            </Button>
          </Space>
        }
      />

      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message={
          dirtyCount > 0
            ? `已填写 ${filledCount} / ${allRows.length} 项，当前有 ${dirtyCount} 项修改尚未保存。`
            : `已填写 ${filledCount} / ${allRows.length} 项；填完直接点右上角「保存全部修改」即可，不用逐项弹窗。`
        }
      />

      {errorText ? (
        <Alert
          type="error"
          showIcon
          message={errorText}
          closable
          onClose={() => setErrorText(null)}
          style={{ marginBottom: 12 }}
        />
      ) : null}

      {photoError ? (
        <Alert
          type="error"
          showIcon
          message="证件照上传失败"
          description={photoError}
          closable
          onClose={() => setPhotoError(null)}
          style={{ marginBottom: 12 }}
        />
      ) : null}

      <input
        ref={photoInputRef}
        type="file"
        accept="image/png,image/jpeg"
        style={{ display: 'none' }}
        data-testid="profile-photo-input"
        onChange={(event) => void handlePhotoPicked(event.target.files?.[0])}
      />

      {fieldsQuery.isLoading && !fieldsQuery.data ? (
        <div className="ag-panel" style={{ padding: 16 }}>
          <Skeleton active paragraph={{ rows: 8 }} />
        </div>
      ) : fieldsQuery.error && !fieldsQuery.data ? (
        <Alert
          type="error"
          showIcon
          message="无法加载个人档案"
          description={describeApiError(fieldsQuery.error)}
        />
      ) : (
        groups.map((group) => (
          <div
            key={group.name}
            className="ag-panel"
            style={{ padding: 16, marginBottom: 14 }}
          >
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                marginBottom: 12,
              }}
            >
              <div className="ag-task-cell-title" style={{ fontSize: 14 }}>
                {group.name}
              </div>
              <span className="ag-muted" style={{ fontSize: 11.5 }}>
                {group.rows.length} 项
              </span>
            </div>
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))',
                gap: '12px 18px',
              }}
            >
              {group.rows.map((row) => (
                <div
                  key={row.key}
                  data-field-key={row.field_key}
                  className="ag-field-block"
                  style={{
                    marginBottom: 0,
                    gridColumn: row.multiline ? '1 / -1' : undefined,
                  }}
                >
                  <label
                    htmlFor={row.isPhoto ? undefined : `profile-field-${row.key}`}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: 6,
                      marginBottom: 4,
                    }}
                  >
                    <span>{row.title}</span>
                    {row.sensitivityDefault !== 'public' ? (
                      <Tag bordered={false} color="purple" style={{ marginInlineEnd: 0 }}>
                        {row.sensitivityDefault === 'secret' ? '机密' : '私密'}
                      </Tag>
                    ) : null}
                  </label>
                  <FieldEditor
                    row={row}
                    value={values[row.key] ?? ''}
                    onChange={(next) =>
                      setValues((prev) => ({ ...prev, [row.key]: next }))
                    }
                    photoBusy={photoUploading}
                    onUploadPhoto={() => photoInputRef.current?.click()}
                  />
                  {row.field &&
                  !row.isPhoto &&
                  (row.sensitivityDefault !== 'public' ||
                    isMaskedValue(row.field.masked_value)) ? (
                    <div className="ag-hint" style={{ marginTop: 3 }}>
                      已加密保存（不显示），留空表示不修改
                    </div>
                  ) : null}
                </div>
              ))}
            </div>
          </div>
        ))
      )}
    </>
  );
}
