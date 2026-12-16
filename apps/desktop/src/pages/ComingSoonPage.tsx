import {
  AuditOutlined,
  BankOutlined,
  BulbOutlined,
  FileTextOutlined,
  IdcardOutlined,
  MessageOutlined,
} from '@ant-design/icons';
import type { ReactNode } from 'react';
import { PageHeader } from '../components/PageHeader';
import type { PageKey } from '../state/route';

interface PlaceholderMeta {
  title: string;
  subtitle: string;
  icon: ReactNode;
  note: string;
}

const PLACEHOLDERS: Partial<Record<PageKey, PlaceholderMeta>> = {
  human: {
    title: '人工介入与投递审核',
    subtitle: '集中处理等待你补充的信息请求，并核对脱敏后的审核清单。',
    icon: <MessageOutlined />,
    note: '该工作区将支持：待回答请求列表、记忆保存范围选择（仅本次 / 当前岗位 / 长期保存）、审核快照脱敏核对、明确的授权确认与核验入口。当前阶段可在「投递任务中心」查看等待状态与实时事件。',
  },
  resumes: {
    title: '我的简历',
    subtitle: '上传 PDF 简历、确认解析结果并管理简历版本。',
    icon: <FileTextOutlined />,
    note: '该工作区将支持：PDF 简历上传、解析字段待确认列表、逐项确认与修订、版本差异预览（不覆盖已确认信息）。当前阶段可通过本地 API 上传简历并在创建任务时选择简历版本。',
  },
  profile: {
    title: '个人档案',
    subtitle: '查看并修订已确认的个人事实、教育经历与偏好字段。',
    icon: <IdcardOutlined />,
    note: '该工作区将支持：档案字段分组展示、敏感字段脱敏显示、修订提交与版本冲突（409）提示、字段确认状态追踪。当前阶段档案字段仍会被 Agent 任务自动读取复用。',
  },
  memories: {
    title: 'AI 记忆',
    subtitle: '管理已确认的个人事实、偏好与任务记忆，支持检索、修订与删除。',
    icon: <BulbOutlined />,
    note: '该工作区将支持：关键词/语义检索、按来源与作用域查看、原地修订（乐观锁）与删除、冲突确认。当前任务的人工回答可写入持续记忆并在后续任务中复用。',
  },
  companies: {
    title: '企业岗位',
    subtitle: '管理企业官网目录与已导入岗位，支持搜索、筛选与手动新增。',
    icon: <BankOutlined />,
    note: '该工作区将支持：企业目录搜索与行业/性质筛选、官方招聘入口打开、手动新增企业与岗位导入。当前阶段在创建投递任务时会自动导入对应岗位信息。',
  },
  applications: {
    title: '投递记录',
    subtitle: '查询已核验的投递结果、回执凭证与投递时间线。',
    icon: <AuditOutlined />,
    note: '该工作区将支持：投递记录列表、结果与凭证查看、筛选与导出。当前阶段可在「求职工作台」的「最近投递」中查看最近记录。',
  },
};

export function ComingSoonPage({ page }: { page: PageKey }) {
  const meta = PLACEHOLDERS[page];
  if (!meta) return null;
  return (
    <>
      <PageHeader title={meta.title} subtitle={meta.subtitle} />
      <div className="ag-panel">
        <div className="ag-panel-body ag-placeholder-body">
          <div className="ag-placeholder-icon">{meta.icon}</div>
          <div className="ag-placeholder-title">即将开放</div>
          <div className="ag-placeholder-text">{meta.note}</div>
        </div>
      </div>
    </>
  );
}
