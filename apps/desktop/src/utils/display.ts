/**
 * User-facing labels for profile fields/groups and privacy-safe value previews.
 * Keeps technical keys in the API layer while rendering plain Chinese in the UI.
 */

export const FIELD_LABELS: Record<string, string> = {
  full_name: '姓名',
  gender: '性别',
  birth_date: '出生日期',
  id_type: '证件类型',
  id_number: '证件号码',
  phone: '手机号',
  email: '邮箱',
  wechat: '微信号',
  emergency_contact_name: '紧急联系人',
  emergency_contact_phone: '紧急联系电话',
  address: '通讯地址',
  ethnicity: '民族',
  political_status: '政治面貌',
  marital_status: '婚姻状况',
  native_place: '籍贯',
  birth_place: '出生地',
  nationality: '国籍',
  photo: '证件照',
  preferred_city: '意向城市',
  track: '求职方向',
  subtrack: '细分岗位',
  summary: '自我评价',
  hobbies: '兴趣爱好',
  offer_status: '手头 Offer 情况',
  skills: '技能特长',
  available_date: '可到岗时间',
  expected_salary: '期望薪资',
  university: '学校',
  major: '专业',
  degree: '最高学历',
  academic_degree: '最高学位',
  study_form: '学习形式',
  graduation_date: '毕业时间',
  work_experience: '实习/工作经历',
  project_experience: '项目经历',
  award: '获奖情况',
  edu_school_2: '第二教育院校',
  edu_major_2: '第二教育专业',
  family_relation: '家庭成员关系',
  family_name: '家庭成员姓名',
  family_employer: '家庭成员工作单位',
  family_phone: '家庭成员电话',
  resume_file: '简历附件',
};

const SENSITIVE_MARKERS = new Set([
  '[SENSITIVE_MASKED]',
  '[REDACTED:PRIVATE]',
  '[REDACTED:SECRET]',
  '[REDACTED]',
]);

export function fieldLabel(fieldKey: string): string {
  return FIELD_LABELS[fieldKey] ?? fieldKey;
}

export function groupLabel(entityKey: string): string {
  if (entityKey === 'self') return '基本信息';
  const patterns: Array<[RegExp, (n: string) => string]> = [
    [/^edu_(\d+)$/, (n) => `教育经历 ${n}`],
    [/^work_(\d+)$/, (n) => `实习/工作经历 ${n}`],
    [/^proj_(\d+)$/, (n) => `项目经历 ${n}`],
    [/^award_(\d+)$/, (n) => `获奖情况 ${n}`],
    [/^family_(\d+)$/, (n) => `家庭成员 ${n}`],
  ];
  for (const [pattern, build] of patterns) {
    const match = entityKey.match(pattern);
    if (match) return build(match[1]);
  }
  return entityKey;
}

export function fieldLocation(entityKey: string, fieldKey: string): string {
  return `${groupLabel(entityKey)} · ${fieldLabel(fieldKey)}`;
}

export function isMaskedValue(value?: string | null): boolean {
  if (!value) return false;
  return SENSITIVE_MARKERS.has(value.trim());
}

export function displayValue(value?: string | null): string {
  if (!value) return '未填写';
  if (isMaskedValue(value)) return '已加密保存（不显示）';
  return value;
}
