import { useMemo, useRef, useState } from 'react';
import {
  Alert,
  App,
  AutoComplete,
  Button,
  Input,
  Modal,
  Select,
  Skeleton,
  Table,
  Tag,
} from 'antd';
import type { TableProps } from 'antd';
import { EditOutlined, ReloadOutlined, UploadOutlined } from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import type { ProfileField, SensitivityLevel } from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { invalidateResumeQueries, useProfileFields } from '../api/hooks';
import { formatDateTime } from '../utils/format';
import { displayValue, fieldLabel, groupLabel } from '../utils/display';

const SENSITIVITY_LABELS: Record<string, string> = {
  public: '普通',
  private: '私密',
  secret: '机密',
};

const FIELD_STATUS_META: Record<string, { label: string; color?: string }> = {
  confirmed: { label: '已确认', color: 'success' },
  pending: { label: '待确认', color: 'geekblue' },
  unconfirmed: { label: '未填写' },
  superseded: { label: '已替代' },
};

type CatalogDef = {
  key: string;
  group: string;
  sensitivity?: SensitivityLevel;
  options?: string[];
  multiline?: boolean;
  placeholder?: string;
  photo?: boolean;
};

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

function EditFieldModal({ row, onClose }: { row: ProfileRowDef; onClose: () => void }) {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const [value, setValue] = useState('');
  const [sensitivity, setSensitivity] = useState<SensitivityLevel>(row.sensitivityDefault);
  const [expiresAt, setExpiresAt] = useState(row.field?.expires_at ?? '');
  const [errorText, setErrorText] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const label = row.title;
  const currentField = row.field;

  const save = async () => {
    const trimmed = value.trim();
    if (!trimmed) {
      setErrorText('请输入新的内容');
      return;
    }
    const expiresTrimmed = expiresAt.trim();
    if (expiresTrimmed && Number.isNaN(Date.parse(expiresTrimmed))) {
      setErrorText('有效期格式不正确');
      return;
    }
    if (submitting) return;
    setSubmitting(true);
    setErrorText(null);
    try {
      const res = currentField
        ? await getBridge().patchProfileField(currentField.field_id, {
            value: trimmed,
            expected_revision: currentField.version,
            sensitivity,
            ...(expiresTrimmed ? { expires_at: expiresTrimmed } : {}),
          })
        : await getBridge().upsertProfileField({
            field_key: row.field_key,
            entity_key: row.entity_key,
            value: trimmed,
            sensitivity,
            ...(expiresTrimmed ? { expires_at: expiresTrimmed } : {}),
          });
      if (res.ok) {
        message.success(`已保存「${label}」`);
        invalidateResumeQueries(qc);
        onClose();
        return;
      }
      const err = new ApiClientError(res.status, res.error);
      if (res.error.code === 'VERSION_CONFLICT') {
        setErrorText(
          `${describeApiError(err)}。这条信息刚被其他窗口更新过，本次修改不会覆盖最新内容，列表已刷新。`,
        );
        invalidateResumeQueries(qc);
      } else {
        setErrorText(describeApiError(err));
      }
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      setSubmitting(false);
    }
  };

  const maskedCurrent = currentField ? displayValue(currentField.masked_value) : '未填写';
  const placeholder =
    row.placeholder ??
    (maskedCurrent.startsWith('已加密保存')
      ? '当前内容已加密保存，请输入新的完整内容'
      : '请输入内容');

  return (
    <Modal
      open
      title={`${currentField ? '修改' : '填写'}「${label}」`}
      width={540}
      onCancel={onClose}
      okText="保存修改"
      cancelText="取消"
      confirmLoading={submitting}
      onOk={() => void save()}
      maskClosable={!submitting}
    >
      <div className="ag-kv">
        <span className="k">所属分类</span>
        <span className="v">{row.group}</span>
      </div>
      <div className="ag-kv" style={{ marginBottom: 12 }}>
        <span className="k">当前内容</span>
        <span className="v">{maskedCurrent}</span>
      </div>

      <div className="ag-field-block" style={{ marginBottom: 12 }}>
        <label htmlFor="profile-edit-value">新的内容</label>
        {row.options ? (
          <AutoComplete
            id="profile-edit-value"
            value={value}
            onChange={(next) => setValue(next)}
            options={row.options.map((item) => ({ value: item }))}
            placeholder={placeholder}
            style={{ width: '100%' }}
          />
        ) : row.multiline ? (
          <Input.TextArea
            id="profile-edit-value"
            value={value}
            onChange={(event) => setValue(event.target.value)}
            placeholder={placeholder}
            autoSize={{ minRows: 2, maxRows: 6 }}
            maxLength={4000}
          />
        ) : (
          <Input
            id="profile-edit-value"
            value={value}
            onChange={(event) => setValue(event.target.value)}
            placeholder={placeholder}
            maxLength={4000}
          />
        )}
      </div>
      {row.options ? (
        <div className="ag-hint" style={{ marginBottom: 10 }}>
          可直接选择，也可输入与网申页面一致的写法：{row.options.join(' / ')}
        </div>
      ) : null}

      <div className="ag-inline-fields" style={{ marginBottom: 8 }}>
        <div className="ag-field-block">
          <label htmlFor="profile-edit-sensitivity">保存方式</label>
          <Select<SensitivityLevel>
            id="profile-edit-sensitivity"
            value={sensitivity}
            onChange={setSensitivity}
            options={[
              { value: 'public', label: '普通内容（可以直接显示）' },
              { value: 'private', label: '私密内容（加密保存，不显示）' },
              { value: 'secret', label: '机密内容（加密保存，不显示）' },
            ]}
          />
        </div>
        <div className="ag-field-block">
          <label htmlFor="profile-edit-expires">有效期（可选）</label>
          <Input
            id="profile-edit-expires"
            value={expiresAt}
            onChange={(event) => setExpiresAt(event.target.value)}
            placeholder="一般留空即可"
          />
        </div>
      </div>
      <div className="ag-hint">
        保存时会自动检查是否已被其他窗口修改；资料填得越完整，Agent 填表时越少打断你。
      </div>
      {errorText ? (
        <Alert type="error" showIcon message={errorText} style={{ marginTop: 12 }} />
      ) : null}
    </Modal>
  );
}

export function ProfilePage() {
  const { message } = App.useApp();
  const fieldsQuery = useProfileFields();
  const qc = useQueryClient();
  const photoInputRef = useRef<HTMLInputElement | null>(null);
  const [search, setSearch] = useState('');
  const [groupFilter, setGroupFilter] = useState<string>('');
  const [editingRow, setEditingRow] = useState<ProfileRowDef | null>(null);
  const [photoError, setPhotoError] = useState<string | null>(null);
  const [photoUploading, setPhotoUploading] = useState(false);

  const fields = fieldsQuery.data?.items ?? [];
  const allRows = useMemo(() => buildRows(fields), [fields]);
  const groupOptions = useMemo(
    () => [...new Set(allRows.map((row) => row.group))].map((group) => ({ value: group, label: group })),
    [allRows],
  );
  const filledCount = useMemo(
    () => allRows.filter((row) => row.isPhoto || Boolean(row.field?.masked_value)).length,
    [allRows],
  );

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return allRows.filter((row) => {
      if (groupFilter && row.group !== groupFilter) return false;
      if (!needle) return true;
      const haystack = [
        row.title,
        row.group,
        row.field_key,
        row.entity_key,
        row.isPhoto
          ? row.field
            ? '已上传证件照'
            : '未上传'
          : displayValue(row.field?.masked_value ?? null),
      ]
        .join(' ')
        .toLowerCase();
      return haystack.includes(needle);
    });
  }, [allRows, groupFilter, search]);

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

  const columns: TableProps<ProfileRowDef>['columns'] = [
    {
      title: '信息',
      key: 'field',
      width: '26%',
      render: (_value, row) => (
        <div>
          <div className="ag-task-cell-title">{row.title}</div>
          <div className="ag-task-cell-id">{row.group}</div>
        </div>
      ),
    },
    {
      title: '内容',
      key: 'masked_value',
      render: (_value, row) => {
        if (row.isPhoto) {
          return row.field ? (
            <span>已上传证件照（加密保存）</span>
          ) : (
            <span className="ag-muted">未上传</span>
          );
        }
        return row.field?.masked_value ? (
          <span>{displayValue(row.field.masked_value)}</span>
        ) : (
          <span className="ag-muted">未填写</span>
        );
      },
    },
    {
      title: '保护方式',
      key: 'sensitivity',
      width: 96,
      render: (_value, row) => {
        const sensitivity = row.field?.sensitivity ?? row.sensitivityDefault;
        return (
          <Tag bordered={false} color={sensitivity === 'public' ? undefined : 'purple'}>
            {SENSITIVITY_LABELS[sensitivity] ?? sensitivity}
          </Tag>
        );
      },
    },
    {
      title: '状态',
      key: 'status',
      width: 96,
      render: (_value, row) => {
        const status = row.isPhoto
          ? row.field
            ? 'confirmed'
            : 'unconfirmed'
          : (row.field?.status ?? 'unconfirmed');
        const meta = FIELD_STATUS_META[status] ?? { label: status };
        return (
          <Tag bordered={false} color={meta.color} style={{ marginInlineEnd: 0 }}>
            {meta.label}
          </Tag>
        );
      },
    },
    {
      title: '更新时间',
      key: 'updated_at',
      width: 156,
      render: (_value, row) => formatDateTime(row.field?.updated_at ?? null),
    },
    {
      title: '',
      key: 'action',
      width: 110,
      align: 'right',
      render: (_value, row) => {
        if (row.isPhoto) {
          return (
            <Button
              size="small"
              type="link"
              icon={<UploadOutlined />}
              style={{ paddingInline: 0 }}
              loading={photoUploading}
              onClick={() => photoInputRef.current?.click()}
            >
              {row.field ? '更换' : '上传'}
            </Button>
          );
        }
        return (
          <Button
            size="small"
            type="link"
            icon={<EditOutlined />}
            style={{ paddingInline: 0 }}
            onClick={() => setEditingRow(row)}
          >
            {row.field ? '修改' : '填写'}
          </Button>
        );
      },
    },
  ];

  return (
    <>
      <PageHeader
        title="个人档案"
        subtitle="个人资料中心：补充常用网申信息，填表时会自动使用；证件号码、证件照等私密资料会加密保存在本机，不显示明文。"
        actions={
          <Button
            icon={<ReloadOutlined />}
            onClick={() => void fieldsQuery.refetch()}
            loading={fieldsQuery.isFetching && !fieldsQuery.isLoading}
          >
            刷新
          </Button>
        }
      />

      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message="把常用信息一次填全，之后每个岗位都能自动使用，减少填表时反复询问。"
      />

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

      <div className="ag-panel ag-table-card">
        <div className="ag-table-toolbar">
          <Input
            allowClear
            placeholder="搜索信息，如 手机号、学校、意向城市"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            style={{ width: 260 }}
          />
          <Select
            allowClear
            placeholder="全部分类"
            value={groupFilter || undefined}
            onChange={(value) => setGroupFilter(value ?? '')}
            options={groupOptions}
            style={{ width: 160 }}
          />
          <span className="ag-muted" style={{ marginLeft: 'auto', fontSize: 11.5 }}>
            已填写 {filledCount} / {allRows.length} 项 · 当前显示 {filtered.length} 项 · 私密和机密内容会加密保存，不直接显示
          </span>
        </div>

        {fieldsQuery.isLoading && !fieldsQuery.data ? (
          <div style={{ padding: 16 }}>
            <Skeleton active paragraph={{ rows: 5 }} />
          </div>
        ) : fieldsQuery.error && !fieldsQuery.data ? (
          <div style={{ padding: 16 }}>
            <Alert
              type="error"
              showIcon
              message="无法加载个人档案"
              description={describeApiError(fieldsQuery.error)}
            />
          </div>
        ) : (
          <Table<ProfileRowDef>
            rowKey="key"
            size="small"
            pagination={false}
            loading={fieldsQuery.isFetching}
            columns={columns}
            dataSource={filtered}
          />
        )}
      </div>

      {editingRow ? (
        <EditFieldModal
          key={`${editingRow.key}-${editingRow.field?.version ?? 0}`}
          row={editingRow}
          onClose={() => setEditingRow(null)}
        />
      ) : null}
    </>
  );
}
