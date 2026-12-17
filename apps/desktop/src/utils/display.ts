/**
 * User-facing labels for profile fields/groups and privacy-safe value previews.
 * Keeps technical keys in the API layer while rendering plain Chinese in the UI.
 */

export const FIELD_LABELS: Record<string, string> = {
  full_name: '姓名',
  phone: '手机号',
  email: '邮箱',
  id_number: '身份证号',
  preferred_city: '意向城市',
  track: '求职方向',
  subtrack: '细分岗位',
  summary: '自我评价',
  skills: '技能特长',
  available_date: '可到岗时间',
  university: '学校',
  major: '专业',
  degree: '学历',
  graduation_date: '毕业时间',
  work_experience: '实习/工作经历',
  project_experience: '项目经历',
  award: '获奖情况',
  edu_school_2: '第二教育院校',
  edu_major_2: '第二教育专业',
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
