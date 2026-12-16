import type { ReactNode } from 'react';

export function PageHeader({
  title,
  subtitle,
  actions,
}: {
  title: string;
  subtitle?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <div className="ag-page-header">
      <div>
        <h1 className="ag-page-title">{title}</h1>
        {subtitle ? <p className="ag-page-subtitle">{subtitle}</p> : null}
      </div>
      {actions ? <div className="ag-page-actions">{actions}</div> : null}
    </div>
  );
}
