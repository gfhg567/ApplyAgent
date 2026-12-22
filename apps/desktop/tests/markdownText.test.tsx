import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { MarkdownText } from '../src/components/MarkdownText';

describe('MarkdownText', () => {
  it('renders bold, inline code, lists, and blockquotes without raw asterisks', () => {
    const sample = [
      '**旧任务已取消 ✅**：`task-c40c6b150dcb` 已取消。',
      '',
      '### 目标岗位',
      '- 岗位：**冬季实习-AI软件研发工程师**',
      '- 链接：`https://nio.jobs.feishu.cn/campus`',
      '',
      '> 提示：请完成登录后继续',
    ].join('\n');

    const { container } = render(<MarkdownText text={sample} />);
    expect(container.textContent).not.toContain('**');
    expect(container.textContent).not.toContain('`');
    expect(container.querySelectorAll('strong').length).toBe(2);
    expect(container.querySelectorAll('code').length).toBe(2);
    expect(container.querySelectorAll('li').length).toBe(2);
    expect(container.querySelector('blockquote')?.textContent).toContain('请完成登录后继续');
  });

  it('escapes raw HTML tags safely as plain text (zero XSS)', () => {
    const { container } = render(
      <MarkdownText text={'正常文本 <script>alert(1)</script> **安全加粗**'} />,
    );
    expect(container.querySelector('script')).toBeNull();
    expect(container.textContent).toContain('<script>alert(1)</script>');
    expect(container.querySelector('strong')?.textContent).toBe('安全加粗');
  });
});
