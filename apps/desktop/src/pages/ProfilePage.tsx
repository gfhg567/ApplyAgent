import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  App,
  AutoComplete,
  Button,
  Input,
  Popconfirm,
  Select,
  Skeleton,
  Space,
  Tag,
} from 'antd';
import { PlusOutlined, ReloadOutlined, SaveOutlined, UploadOutlined } from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import type {
  ProfileAttachment,
  ProfileAttachmentCategory,
  ProfileField,
  SensitivityLevel,
} from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import {
  invalidateResumeQueries,
  useProfileAttachments,
  useProfileFields,
} from '../api/hooks';
import { fieldLabel, groupLabel, isMaskedValue } from '../utils/display';
import { formatBytes, formatDateTime } from '../utils/format';

const GROUP_BASIC = '基本信息';
const GROUP_CONTACT = '联系方式';
const GROUP_PREFERENCE = '求职偏好';

const MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024;

const ATTACHMENT_CATEGORY_OPTIONS: Array<{
  value: ProfileAttachmentCategory;
  label: string;
}> = [
  { value: 'transcript', label: '成绩单' },
  { value: 'certificate', label: '证书' },
  { value: 'portfolio', label: '作品集' },
  { value: 'other', label: '其他' },
];

const ATTACHMENT_MIME_LABELS: Record<string, string> = {
  'application/pdf': 'PDF',
  'image/png': 'PNG',
  'image/jpeg': 'JPG',
  'text/plain': 'TXT',
};

function attachmentCategoryLabel(category: string): string {
  return ATTACHMENT_CATEGORY_OPTIONS.find((item) => item.value === category)?.label ?? '其他';
}

function resolveAttachmentMime(file: File): string {
  if (['application/pdf', 'image/png', 'image/jpeg', 'text/plain'].includes(file.type)) {
    return file.type;
  }
  if (file.type && file.type !== 'application/octet-stream') return '';
  const lower = file.name.toLowerCase();
  if (lower.endsWith('.pdf')) return 'application/pdf';
  if (lower.endsWith('.png')) return 'image/png';
  if (lower.endsWith('.jpg') || lower.endsWith('.jpeg')) return 'image/jpeg';
  if (lower.endsWith('.txt')) return 'text/plain';
  return '';
}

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
  { key: 'preferred_city', group: GROUP_PREFERENCE, placeholder: '例如 深圳' },
  { key: 'available_date', group: GROUP_PREFERENCE, placeholder: '例如 2027-07' },
  { key: 'expected_salary', group: GROUP_PREFERENCE, placeholder: '例如 15-20' },
  { key: 'track', group: GROUP_PREFERENCE },
  { key: 'subtrack', group: GROUP_PREFERENCE },
  { key: 'summary', group: GROUP_PREFERENCE, multiline: true },
  { key: 'hobbies', group: GROUP_PREFERENCE, multiline: true },
  { key: 'offer_status', group: GROUP_PREFERENCE, placeholder: '例如 暂无 / 已有 1 个 offer' },
];

type EntryFieldDef = {
  key: string;
  label: string;
  placeholder?: string;
  sensitivity: SensitivityLevel;
  options?: string[];
  multiline?: boolean;
  maxLength?: number;
};

type EntrySectionDef = {
  id: string;
  title: string;
  description: string;
  addLabel: string;
  itemLabel: string;
  entityPattern: RegExp;
  newEntityPrefix: string;
  fields: EntryFieldDef[];
  requireKeys: string[];
  requireMessage: string;
  emptyText: string;
  testId: string;
  includeSelf?: boolean;
};

const ENTRY_SECTIONS: EntrySectionDef[] = [
  {
    id: 'education',
    title: '教育经历',
    description: '可添加多段教育经历；上传简历后会自动解析到这里，修改后点「保存全部修改」生效。',
    addLabel: '添加教育经历',
    itemLabel: '教育经历',
    entityPattern: /^edu_[0-9]{1,3}$/,
    newEntityPrefix: 'edu',
    includeSelf: true,
    requireKeys: ['university'],
    requireMessage: '请填写「{label}」的学校名称',
    emptyText: '暂无教育经历，可上传简历自动解析，或点击右上角「添加教育经历」。',
    testId: 'profile-education-section',
    fields: [
      { key: 'university', label: '学校', placeholder: '例如 星海理工大学', sensitivity: 'public' },
      { key: 'major', label: '专业', placeholder: '例如 计算机科学与技术', sensitivity: 'public' },
      {
        key: 'degree',
        label: '学历',
        placeholder: '请选择或填写学历',
        sensitivity: 'public',
        options: ['大专', '本科', '硕士研究生', '博士研究生', 'MBA', '其他'],
      },
      {
        key: 'academic_degree',
        label: '学位',
        placeholder: '请选择或填写学位',
        sensitivity: 'public',
        options: ['无', '学士', '硕士', '博士'],
      },
      {
        key: 'study_form',
        label: '学习形式',
        placeholder: '例如 全日制',
        sensitivity: 'public',
        options: ['全日制', '非全日制', '自考', '成人教育', '网络教育', '其他'],
      },
      { key: 'graduation_date', label: '毕业时间', placeholder: '例如 2028-06', sensitivity: 'public' },
    ],
  },
  {
    id: 'work',
    title: '实习/工作经历',
    description: '可添加多段经历；上传简历后会自动解析到这里。',
    addLabel: '添加实习/工作经历',
    itemLabel: '实习/工作经历',
    entityPattern: /^work_[0-9]{1,3}$/,
    newEntityPrefix: 'work',
    requireKeys: ['work_experience'],
    requireMessage: '请填写「{label}」的经历内容',
    emptyText: '暂无实习/工作经历，可上传简历自动解析，或点击右上角「添加实习/工作经历」。',
    testId: 'profile-work-section',
    fields: [
      {
        key: 'work_experience',
        label: '经历内容',
        placeholder: '例如：2024.06-2024.09 某公司 后端开发实习生\n负责接口开发与测试自动化。',
        sensitivity: 'public',
        multiline: true,
        maxLength: 4000,
      },
    ],
  },
  {
    id: 'project',
    title: '项目/科研经历',
    description: '可添加多段项目经历；上传简历后会自动解析到这里。',
    addLabel: '添加项目经历',
    itemLabel: '项目经历',
    entityPattern: /^proj_[0-9]{1,3}$/,
    newEntityPrefix: 'proj',
    requireKeys: ['project_experience'],
    requireMessage: '请填写「{label}」的项目内容',
    emptyText: '暂无项目经历，可上传简历自动解析，或点击右上角「添加项目经历」。',
    testId: 'profile-project-section',
    fields: [
      {
        key: 'project_experience',
        label: '项目内容',
        placeholder: '例如：2023.03-2024.05 智能问答系统 核心开发者\n负责检索与编排模块。',
        sensitivity: 'public',
        multiline: true,
        maxLength: 4000,
      },
    ],
  },
  {
    id: 'award',
    title: '获奖情况',
    description: '可添加多条获奖记录；上传简历后会自动解析到这里。',
    addLabel: '添加获奖记录',
    itemLabel: '获奖记录',
    entityPattern: /^award_[0-9]{1,3}$/,
    newEntityPrefix: 'award',
    requireKeys: ['award'],
    requireMessage: '请填写「{label}」的获奖内容',
    emptyText: '暂无获奖记录，可上传简历自动解析，或点击右上角「添加获奖记录」。',
    testId: 'profile-award-section',
    fields: [
      {
        key: 'award',
        label: '获奖内容',
        placeholder: '例如：2023.10 国家奖学金',
        sensitivity: 'public',
        multiline: true,
        maxLength: 2000,
      },
    ],
  },
  {
    id: 'family',
    title: '家庭成员',
    description: '可添加多位亲属；填写关系、姓名、工作单位、联系电话，姓名和联系电话会加密保存。',
    addLabel: '添加家庭成员',
    itemLabel: '家庭成员',
    entityPattern: /^family_[0-9]{1,3}$/,
    newEntityPrefix: 'family',
    requireKeys: ['family_relation', 'family_name'],
    requireMessage: '请填写「{label}」的关系和姓名',
    emptyText: '暂未填写家庭成员，可点击右上角「添加家庭成员」。',
    testId: 'profile-family-section',
    fields: [
      {
        key: 'family_relation',
        label: '关系',
        placeholder: '例如 父亲',
        sensitivity: 'public',
        options: ['父亲', '母亲', '兄弟姐妹', '配偶', '子女', '其他'],
        maxLength: 200,
      },
      {
        key: 'family_name',
        label: '姓名',
        placeholder: '请输入姓名',
        sensitivity: 'private',
        maxLength: 200,
      },
      {
        key: 'family_employer',
        label: '工作单位',
        placeholder: '例如 某公司 / 退休 / 务农',
        sensitivity: 'public',
        maxLength: 200,
      },
      {
        key: 'family_phone',
        label: '联系电话',
        placeholder: '请输入联系电话',
        sensitivity: 'private',
        maxLength: 200,
      },
    ],
  },
];

function isEntryField(field: ProfileField): boolean {
  return ENTRY_SECTIONS.some((section) => {
    if (!section.fields.some((def) => def.key === field.field_key)) return false;
    return (
      section.entityPattern.test(field.entity_key) ||
      (section.includeSelf === true && field.entity_key === 'self')
    );
  });
}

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
    if (isEntryField(field)) continue;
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

type EntryValue = Record<string, string>;

interface EntryRow {
  key: string;
  entity_key: string | null;
  fields: Record<string, ProfileField>;
}

interface EntrySectionState {
  rows: EntryRow[];
  values: Record<string, EntryValue>;
  baseline: Record<string, EntryValue>;
  removed: string[];
}

function emptyEntryValue(section: EntrySectionDef): EntryValue {
  const value: EntryValue = {};
  for (const def of section.fields) value[def.key] = '';
  return value;
}

function entityNumber(entityKey: string | null): number {
  if (!entityKey) return 0;
  const match = /_(\d+)$/.exec(entityKey);
  return match ? Number(match[1]) : 0;
}

function buildEntryRows(section: EntrySectionDef, fields: ProfileField[]): EntryRow[] {
  const keySet = new Set(section.fields.map((def) => def.key));
  const map = new Map<string, EntryRow>();
  for (const field of fields) {
    if (!keySet.has(field.field_key)) continue;
    const belongs =
      section.entityPattern.test(field.entity_key) ||
      (section.includeSelf === true && field.entity_key === 'self');
    if (!belongs) continue;
    if (!field.current_revision_id || field.masked_value === null) continue;
    let row = map.get(field.entity_key);
    if (!row) {
      row = { key: field.entity_key, entity_key: field.entity_key, fields: {} };
      map.set(field.entity_key, row);
    }
    row.fields[field.field_key] = field;
  }
  const rows = [...map.values()];
  rows.sort((a, b) => {
    if (a.entity_key === 'self') return -1;
    if (b.entity_key === 'self') return 1;
    return entityNumber(a.entity_key) - entityNumber(b.entity_key);
  });
  return rows;
}

function initialEntryValue(
  section: EntrySectionDef,
  fields: Record<string, ProfileField>,
): EntryValue {
  const value = emptyEntryValue(section);
  for (const def of section.fields) {
    const field = fields[def.key];
    if (
      field &&
      field.sensitivity === 'public' &&
      field.masked_value &&
      !isMaskedValue(field.masked_value)
    ) {
      value[def.key] = field.masked_value;
    }
  }
  return value;
}

function buildEntryStates(fields: ProfileField[]): Record<string, EntrySectionState> {
  const states: Record<string, EntrySectionState> = {};
  for (const section of ENTRY_SECTIONS) {
    const rows = buildEntryRows(section, fields);
    const values: Record<string, EntryValue> = {};
    for (const row of rows) values[row.key] = initialEntryValue(section, row.fields);
    states[section.id] = { rows, values, baseline: values, removed: [] };
  }
  return states;
}

interface EntryWrite {
  rowLabel: string;
  entity_key: string;
  field_key: string;
  value: string;
  sensitivity: SensitivityLevel;
  existing: ProfileField | null;
}

interface EntryPlan {
  error: string | null;
  writes: EntryWrite[];
  deletes: string[];
}

function planEntryWrites(
  states: Record<string, EntrySectionState>,
  fields: ProfileField[],
): EntryPlan {
  const writes: EntryWrite[] = [];
  const deletes: string[] = [];
  for (const section of ENTRY_SECTIONS) {
    const state = states[section.id];
    if (!state) continue;
    deletes.push(...state.removed);
    let nextIndex =
      Math.max(
        0,
        ...fields
          .filter((field) => section.entityPattern.test(field.entity_key))
          .map((field) => entityNumber(field.entity_key)),
        ...state.rows.map((row) => entityNumber(row.entity_key)),
      ) + 1;
    for (let i = 0; i < state.rows.length; i += 1) {
      const row = state.rows[i];
      const current = state.values[row.key] ?? emptyEntryValue(section);
      const base = state.baseline[row.key] ?? emptyEntryValue(section);
      const rowLabel = `${section.itemLabel} ${i + 1}`;
      if (!row.entity_key) {
        if (!section.fields.some((def) => (current[def.key] ?? '').trim())) continue;
        if (section.requireKeys.some((key) => !(current[key] ?? '').trim())) {
          return {
            error: section.requireMessage.replace('{label}', rowLabel),
            writes: [],
            deletes: [],
          };
        }
        const newEntityKey = `${section.newEntityPrefix}_${nextIndex}`;
        nextIndex += 1;
        for (const def of section.fields) {
          const value = (current[def.key] ?? '').trim();
          if (!value) continue;
          writes.push({
            rowLabel,
            entity_key: newEntityKey,
            field_key: def.key,
            value,
            sensitivity: def.sensitivity,
            existing: null,
          });
        }
        continue;
      }
      const entityKey = row.entity_key;
      for (const def of section.fields) {
        const existing = row.fields[def.key] ?? null;
        const value = (current[def.key] ?? '').trim();
        if (existing && def.sensitivity === 'public' && !value && (base[def.key] ?? '').trim()) {
          return {
            error: `「${rowLabel} · ${def.label}」不能留空`,
            writes: [],
            deletes: [],
          };
        }
        if (!value || value === (base[def.key] ?? '').trim()) continue;
        writes.push({
          rowLabel,
          entity_key: entityKey,
          field_key: def.key,
          value,
          sensitivity: existing
            ? (existing.sensitivity as SensitivityLevel) || def.sensitivity
            : def.sensitivity,
          existing,
        });
      }
    }
  }
  return { error: null, writes, deletes };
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
  const attachmentsQuery = useProfileAttachments();
  const qc = useQueryClient();
  const photoInputRef = useRef<HTMLInputElement | null>(null);
  const attachmentInputRef = useRef<HTMLInputElement | null>(null);
  const newEntryCounter = useRef(0);
  const [values, setValues] = useState<Record<string, string>>({});
  const [baseline, setBaseline] = useState<Record<string, string>>({});
  const [entryStates, setEntryStates] = useState<Record<string, EntrySectionState>>({});
  const [saving, setSaving] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [photoError, setPhotoError] = useState<string | null>(null);
  const [photoUploading, setPhotoUploading] = useState(false);
  const [attachmentCategory, setAttachmentCategory] =
    useState<ProfileAttachmentCategory>('other');
  const [attachmentError, setAttachmentError] = useState<string | null>(null);
  const [attachmentUploading, setAttachmentUploading] = useState(false);
  const [deletingAttachment, setDeletingAttachment] = useState<string | null>(null);

  const fields = fieldsQuery.data?.items ?? [];
  const attachments = attachmentsQuery.data?.items ?? [];
  const allRows = useMemo(() => buildRows(fields), [fields]);

  useEffect(() => {
    if (!fieldsQuery.data) return;
    const rows = buildRows(fieldsQuery.data.items);
    const next: Record<string, string> = {};
    for (const row of rows) next[row.key] = initialValue(row);
    setValues(next);
    setBaseline(next);
    setEntryStates(buildEntryStates(fieldsQuery.data.items));
  }, [fieldsQuery.data]);

  const groups = useMemo(() => {
    const order = [GROUP_BASIC, GROUP_CONTACT, GROUP_PREFERENCE];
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

  const entryDirtyCount = useMemo(() => {
    let count = 0;
    for (const section of ENTRY_SECTIONS) {
      const state = entryStates[section.id];
      if (!state) continue;
      count += state.removed.length;
      for (const row of state.rows) {
        const current = state.values[row.key] ?? emptyEntryValue(section);
        if (!row.entity_key) {
          if (section.fields.some((def) => (current[def.key] ?? '').trim())) count += 1;
          continue;
        }
        const base = state.baseline[row.key] ?? emptyEntryValue(section);
        if (
          section.fields.some(
            (def) => (current[def.key] ?? '').trim() !== (base[def.key] ?? '').trim(),
          )
        ) {
          count += 1;
        }
      }
    }
    return count;
  }, [entryStates]);

  const totalDirty = dirtyCount + entryDirtyCount;

  const addEntry = (section: EntrySectionDef) => {
    newEntryCounter.current += 1;
    const key = `${section.id}:new:${newEntryCounter.current}`;
    setEntryStates((prev) => {
      const state = prev[section.id] ?? { rows: [], values: {}, baseline: {}, removed: [] };
      return {
        ...prev,
        [section.id]: {
          ...state,
          rows: [...state.rows, { key, entity_key: null, fields: {} }],
          values: { ...state.values, [key]: emptyEntryValue(section) },
        },
      };
    });
  };

  const removeEntry = (section: EntrySectionDef, row: EntryRow) => {
    setEntryStates((prev) => {
      const state = prev[section.id];
      if (!state) return prev;
      const nextValues = { ...state.values };
      delete nextValues[row.key];
      const removed =
        row.entity_key && row.entity_key !== 'self' && !state.removed.includes(row.entity_key)
          ? [...state.removed, row.entity_key]
          : state.removed;
      return {
        ...prev,
        [section.id]: {
          ...state,
          rows: state.rows.filter((item) => item.key !== row.key),
          values: nextValues,
          removed,
        },
      };
    });
  };

  const updateEntryValue = (
    section: EntrySectionDef,
    rowKey: string,
    fieldKey: string,
    next: string,
  ) => {
    setEntryStates((prev) => {
      const state = prev[section.id];
      if (!state) return prev;
      const current = state.values[rowKey] ?? emptyEntryValue(section);
      return {
        ...prev,
        [section.id]: {
          ...state,
          values: { ...state.values, [rowKey]: { ...current, [fieldKey]: next } },
        },
      };
    });
  };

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

  const handleAttachmentPicked = async (file: File | undefined) => {
    setAttachmentError(null);
    if (!file) return;
    const mimeType = resolveAttachmentMime(file);
    if (!mimeType) {
      setAttachmentError('只支持 PDF、PNG、JPG 或 TXT 文件');
      return;
    }
    if (file.size > MAX_ATTACHMENT_BYTES) {
      setAttachmentError('单个附件不能超过 5MB');
      return;
    }
    setAttachmentUploading(true);
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      const res = await getBridge().uploadProfileAttachment({
        fileName: file.name,
        mimeType,
        bytes,
        category: attachmentCategory,
      });
      if (res.ok) {
        message.success('附件已加密保存');
        invalidateResumeQueries(qc);
        void attachmentsQuery.refetch();
        return;
      }
      setAttachmentError(describeApiError(new ApiClientError(res.status, res.error)));
    } catch (exc) {
      setAttachmentError(describeApiError(exc));
    } finally {
      setAttachmentUploading(false);
      if (attachmentInputRef.current) attachmentInputRef.current.value = '';
    }
  };

  const deleteAttachment = async (att: ProfileAttachment) => {
    if (deletingAttachment) return;
    setDeletingAttachment(att.attachment_id);
    setAttachmentError(null);
    try {
      const res = await getBridge().deleteProfileAttachment(att.attachment_id);
      if (res.ok) {
        message.success(`已删除「${att.display_name}」`);
        invalidateResumeQueries(qc);
        void attachmentsQuery.refetch();
      } else {
        setAttachmentError(describeApiError(new ApiClientError(res.status, res.error)));
      }
    } catch (exc) {
      setAttachmentError(describeApiError(exc));
    } finally {
      setDeletingAttachment(null);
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

    const plan = planEntryWrites(entryStates, fields);
    if (plan.error) {
      setErrorText(plan.error);
      return;
    }
    if (changes.length === 0 && plan.writes.length === 0 && plan.deletes.length === 0) {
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
              `保存「${row.title}」时发现这条信息刚在别处被更新，已刷新为最新内容，本次修改没有覆盖。`,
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

      for (const entityKey of plan.deletes) {
        const res = await getBridge().deleteProfileEntity(entityKey);
        if (!res.ok) {
          setErrorText(
            `删除失败：${describeApiError(new ApiClientError(res.status, res.error))}`,
          );
          return;
        }
      }

      for (const write of plan.writes) {
        const res = write.existing
          ? await getBridge().patchProfileField(write.existing.field_id, {
              value: write.value,
              expected_revision: write.existing.version,
              sensitivity: write.sensitivity,
            })
          : await getBridge().upsertProfileField({
              field_key: write.field_key,
              entity_key: write.entity_key,
              value: write.value,
              sensitivity: write.sensitivity,
            });
        if (!res.ok) {
          if (res.error.code === 'VERSION_CONFLICT') {
            setErrorText(
              `保存「${write.rowLabel}」时发现这条信息刚在别处被更新，已刷新为最新内容，本次修改没有覆盖。`,
            );
            invalidateResumeQueries(qc);
            await fieldsQuery.refetch();
            return;
          }
          setErrorText(
            `保存「${write.rowLabel}」失败：${describeApiError(new ApiClientError(res.status, res.error))}`,
          );
          return;
        }
      }

      const total = changes.length + plan.writes.length + plan.deletes.length;
      message.success(`已保存 ${total} 项修改`);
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
        subtitle="个人资料中心：上传简历后会自动识别并填入教育、项目、实习等经历与其他信息，也可以直接补充；填完点一次「保存全部修改」。私密资料会加密保存，不会显示明文。"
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
              disabled={totalDirty === 0}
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
          totalDirty > 0
            ? `已填写 ${filledCount} / ${allRows.length} 项基本资料，当前有 ${totalDirty} 项修改尚未保存。`
            : `已填写 ${filledCount} / ${allRows.length} 项基本资料；填完直接点右上角「保存全部修改」即可，不用逐项弹窗。`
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

      {attachmentError ? (
        <Alert
          type="error"
          showIcon
          message="附件操作失败"
          description={attachmentError}
          closable
          onClose={() => setAttachmentError(null)}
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
      <input
        ref={attachmentInputRef}
        type="file"
        accept=".pdf,.png,.jpg,.jpeg,.txt,application/pdf,image/png,image/jpeg,text/plain"
        style={{ display: 'none' }}
        data-testid="profile-attachment-input"
        onChange={(event) => void handleAttachmentPicked(event.target.files?.[0])}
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
        <>
          {groups.map((group) => (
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
          ))}

          {ENTRY_SECTIONS.map((section) => {
            const state = entryStates[section.id] ?? {
              rows: [],
              values: {},
              baseline: {},
              removed: [],
            };
            return (
              <div
                key={section.id}
                className="ag-panel"
                style={{ padding: 16, marginBottom: 14 }}
                data-testid={section.testId}
              >
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    marginBottom: 12,
                    gap: 12,
                  }}
                >
                  <div>
                    <div className="ag-task-cell-title" style={{ fontSize: 14 }}>
                      {section.title}
                    </div>
                    <div className="ag-hint" style={{ marginTop: 2 }}>
                      {section.description}
                    </div>
                  </div>
                  <Button size="small" icon={<PlusOutlined />} onClick={() => addEntry(section)}>
                    {section.addLabel}
                  </Button>
                </div>
                {state.rows.length === 0 ? (
                  <div className="ag-empty-inline">{section.emptyText}</div>
                ) : (
                  <div
                    style={{
                      display: 'grid',
                      gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))',
                      gap: 12,
                    }}
                  >
                    {state.rows.map((row, index) => {
                      const current = state.values[row.key] ?? emptyEntryValue(section);
                      const rowLabel = `${section.itemLabel} ${index + 1}`;
                      const cardKey = row.entity_key ?? row.key;
                      const isFamily = section.id === 'family';
                      return (
                        <div
                          key={row.key}
                          data-family-key={isFamily ? cardKey : undefined}
                          data-entry-key={isFamily ? undefined : cardKey}
                          style={{
                            border: '1px solid var(--ag-border)',
                            borderRadius: 8,
                            padding: 12,
                          }}
                        >
                          <div
                            style={{
                              display: 'flex',
                              alignItems: 'center',
                              justifyContent: 'space-between',
                              marginBottom: 8,
                            }}
                          >
                            <span className="ag-task-cell-title">{rowLabel}</span>
                            {row.entity_key !== 'self' ? (
                              <Button
                                size="small"
                                type="text"
                                danger
                                onClick={() => removeEntry(section, row)}
                              >
                                删除
                              </Button>
                            ) : null}
                          </div>
                          <div
                            style={{
                              display: 'grid',
                              gridTemplateColumns:
                                section.fields.length === 1
                                  ? '1fr'
                                  : 'repeat(2, minmax(0, 1fr))',
                              gap: 10,
                            }}
                          >
                            {section.fields.map((def) => {
                              const field = row.fields[def.key];
                              const inputId = `${section.id}-${row.key}-${def.key}`;
                              const hiddenExisting =
                                Boolean(field) &&
                                (field.sensitivity !== 'public' ||
                                  isMaskedValue(field.masked_value));
                              const placeholder = hiddenExisting
                                ? '已加密保存，不显示；留空表示不修改'
                                : (def.placeholder ?? '未填写');
                              return (
                                <div
                                  key={def.key}
                                  className="ag-field-block"
                                  data-family-field={isFamily ? def.key : undefined}
                                  data-entry-field={isFamily ? undefined : def.key}
                                  style={{
                                    marginBottom: 0,
                                    gridColumn:
                                      section.fields.length === 1 || def.multiline
                                        ? '1 / -1'
                                        : undefined,
                                  }}
                                >
                                  <label
                                    htmlFor={inputId}
                                    style={{
                                      display: 'flex',
                                      alignItems: 'center',
                                      gap: 6,
                                      marginBottom: 4,
                                    }}
                                  >
                                    <span>{def.label}</span>
                                    {def.sensitivity !== 'public' ? (
                                      <Tag
                                        bordered={false}
                                        color="purple"
                                        style={{ marginInlineEnd: 0 }}
                                      >
                                        私密
                                      </Tag>
                                    ) : null}
                                  </label>
                                  {def.options ? (
                                    <AutoComplete
                                      id={inputId}
                                      value={current[def.key] ?? ''}
                                      onChange={(next) =>
                                        updateEntryValue(section, row.key, def.key, next)
                                      }
                                      options={def.options.map((item) => ({ value: item }))}
                                      placeholder={placeholder}
                                      style={{ width: '100%' }}
                                      filterOption={(input, option) =>
                                        (option?.value ?? '')
                                          .toLowerCase()
                                          .includes(input.toLowerCase())
                                      }
                                    />
                                  ) : def.multiline ? (
                                    <Input.TextArea
                                      id={inputId}
                                      value={current[def.key] ?? ''}
                                      onChange={(event) =>
                                        updateEntryValue(
                                          section,
                                          row.key,
                                          def.key,
                                          event.target.value,
                                        )
                                      }
                                      placeholder={placeholder}
                                      autoSize={{ minRows: 3, maxRows: 7 }}
                                      maxLength={def.maxLength ?? 4000}
                                    />
                                  ) : (
                                    <Input
                                      id={inputId}
                                      value={current[def.key] ?? ''}
                                      onChange={(event) =>
                                        updateEntryValue(
                                          section,
                                          row.key,
                                          def.key,
                                          event.target.value,
                                        )
                                      }
                                      placeholder={placeholder}
                                      maxLength={def.maxLength ?? 4000}
                                    />
                                  )}
                                  {hiddenExisting ? (
                                    <div className="ag-hint" style={{ marginTop: 3 }}>
                                      已加密保存（不显示），留空表示不修改
                                    </div>
                                  ) : null}
                                </div>
                              );
                            })}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            );
          })}

          <div
            className="ag-panel"
            style={{ padding: 16, marginBottom: 14 }}
            data-testid="profile-attachments-section"
          >
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                marginBottom: 12,
                gap: 12,
              }}
            >
              <div>
                <div className="ag-task-cell-title" style={{ fontSize: 14 }}>
                  其他附件
                </div>
                <div className="ag-hint" style={{ marginTop: 2 }}>
                  上传成绩单、证书、作品集等材料（PDF、PNG、JPG、TXT，单个不超过 5MB）；附件会加密保存在本机，后续填表需要上传附件时可以使用。
                </div>
              </div>
              <Space size={8} wrap>
                <Select<ProfileAttachmentCategory>
                  size="small"
                  value={attachmentCategory}
                  onChange={(value) => setAttachmentCategory(value)}
                  style={{ width: 108 }}
                  options={ATTACHMENT_CATEGORY_OPTIONS}
                  aria-label="附件类型"
                />
                <Button
                  size="small"
                  icon={<UploadOutlined />}
                  loading={attachmentUploading}
                  onClick={() => attachmentInputRef.current?.click()}
                >
                  上传附件
                </Button>
              </Space>
            </div>
            {attachmentsQuery.isLoading && !attachmentsQuery.data ? (
              <Skeleton active paragraph={{ rows: 2 }} />
            ) : attachments.length === 0 ? (
              <div className="ag-empty-inline">
                暂无其他附件，可点击右上角上传成绩单、证书或作品集。
              </div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {attachments.map((att) => (
                  <div
                    key={att.attachment_id}
                    data-attachment-id={att.attachment_id}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: 12,
                      border: '1px solid var(--ag-border)',
                      borderRadius: 8,
                      padding: '8px 12px',
                    }}
                  >
                    <div style={{ minWidth: 0 }}>
                      <div className="ag-task-cell-title" style={{ wordBreak: 'break-all' }}>
                        {att.display_name}
                      </div>
                      <div className="ag-task-cell-id">
                        {attachmentCategoryLabel(att.category)} ·{' '}
                        {ATTACHMENT_MIME_LABELS[att.mime] ?? att.mime} ·{' '}
                        {formatBytes(att.size_bytes)} · 上传于 {formatDateTime(att.created_at)} ·
                        已加密保存
                      </div>
                    </div>
                    <Popconfirm
                      title={`删除「${att.display_name}」？`}
                      description="删除后不会再被后续投递使用；已经上传到网站的内容无法撤回。"
                      okText="确认删除"
                      cancelText="取消"
                      onConfirm={() => void deleteAttachment(att)}
                    >
                      <Button
                        size="small"
                        danger
                        loading={deletingAttachment === att.attachment_id}
                      >
                        删除
                      </Button>
                    </Popconfirm>
                  </div>
                ))}
              </div>
            )}
          </div>
        </>
      )}
    </>
  );
}
