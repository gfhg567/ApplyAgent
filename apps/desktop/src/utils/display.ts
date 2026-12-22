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
  height: '身高 (cm)',
  weight: '体重 (kg)',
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
  accept_role_adjust: '是否接受岗位调剂',
  accept_city_adjust: '是否接受城市调剂',
  referral_code: '内推码',
  has_internship: '是否有实习经历',
  has_campus_experience: '是否有校园经历',
  has_project_experience: '是否有项目经历',
  has_publications: '是否有论文/专利',
  has_awards: '是否有获奖经历',
  university: '学校',
  major: '专业',
  second_major: '第二专业',
  degree: '学历',
  academic_degree: '学位',
  study_form: '学习形式',
  start_date: '开始时间',
  end_date: '结束时间',
  graduation_date: '毕业时间',
  gpa: '成绩 / GPA',
  rank: '成绩排名',
  research_direction: '研究方向',
  company: '公司/单位名称',
  role: '职位/角色',
  work_experience: '实习/工作内容',
  project_name: '项目名称',
  project_experience: '项目职责与成果',
  organization: '组织/社团名称',
  org_level: '组织层级',
  duty: '职责与主要成果',
  pub_type: '成果类型',
  title: '论文/专利名称',
  author_order: '作者排序',
  venue_type: '期刊/会议级别',
  pub_date: '发表/授权时间',
  competition: '赛事/评选名称',
  award_name: '奖项名称',
  award_type: '获奖类型',
  award_level: '获奖级别',
  award_rank: '奖项等级',
  award_date: '获奖时间',
  award: '获奖情况',
  language: '语种',
  certificate: '证书类型',
  score: '分数/等级',
  proficiency: '熟练程度',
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
    [/^campus_(\d+)$/, (n) => `校园经历 ${n}`],
    [/^paper_(\d+)$/, (n) => `论文/科研成果 ${n}`],
    [/^award_(\d+)$/, (n) => `获奖情况 ${n}`],
    [/^lang_(\d+)$/, (n) => `语言能力 ${n}`],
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
