import type { ReactNode } from 'react';
import { navigate, type PageKey } from '../state/route';

export interface HubTabItem {
  key: PageKey;
  label: string;
  icon?: ReactNode;
  badge?: number;
}

export function HubTabsBar({
  activeKey,
  items,
}: {
  activeKey: PageKey;
  items: HubTabItem[];
}) {
  return (
    <div className="ag-hub-tabs" role="tablist">
      {items.map((item) => {
        const active = item.key === activeKey;
        return (
          <button
            key={item.key}
            type="button"
            role="tab"
            aria-selected={active}
            className={`ag-hub-tab${active ? ' active' : ''}`}
            onClick={() => navigate(item.key)}
            data-hub-tab={item.key}
          >
            {item.icon}
            <span>{item.label}</span>
            {item.badge && item.badge > 0 ? (
              <span className="ag-hub-tab-badge">{item.badge}</span>
            ) : null}
          </button>
        );
      })}
    </div>
  );
}
