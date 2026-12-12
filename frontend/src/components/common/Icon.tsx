import React from 'react';

// 16px line icons in the Cloudscape style. Stroke uses currentColor so the icon
// takes the color of the surrounding text (status colors, links, nav).
export type IconName =
  | 'status-positive' | 'status-negative' | 'status-warning' | 'status-info' | 'status-pending'
  | 'check' | 'close' | 'menu' | 'sun' | 'moon' | 'user' | 'external'
  | 'maximize' | 'minimize' | 'file' | 'angle-down' | 'angle-right' | 'search' | 'refresh';

const paths: Record<IconName, React.ReactNode> = {
  'status-positive': <><circle cx="8" cy="8" r="7" /><polyline points="4.5 8 7 10.5 11.5 5.5" /></>,
  'status-negative': <><circle cx="8" cy="8" r="7" /><path d="M5.5 5.5l5 5M10.5 5.5l-5 5" /></>,
  'status-warning': <><path d="M8 1.5l7 13H1z" /><path d="M8 6v4M8 12v.5" /></>,
  'status-info': <><circle cx="8" cy="8" r="7" /><path d="M8 7v5M8 4.5V5" /></>,
  'status-pending': <><circle cx="8" cy="8" r="7" /><polyline points="8 4 8 8 10.5 9.5" /></>,
  check: <polyline points="2.5 8.5 6 12 13.5 4" />,
  close: <path d="M3 3l10 10M13 3L3 13" />,
  menu: <path d="M1.5 3.5h13M1.5 8h13M1.5 12.5h13" />,
  sun: <><circle cx="8" cy="8" r="3" /><path d="M8 1v1.5M8 13.5V15M1 8h1.5M13.5 8H15M3 3l1 1M12 12l1 1M3 13l1-1M12 4l1-1" /></>,
  moon: <path d="M13.5 10A6 6 0 0 1 6 2.5a6 6 0 1 0 7.5 7.5z" />,
  user: <><circle cx="8" cy="5" r="3" /><path d="M2 15c0-3.3 2.7-5 6-5s6 1.7 6 5" /></>,
  external: <><path d="M10 2h4v4M14 2L7.5 8.5" /><path d="M12 9.5V14H2V4h4.5" /></>,
  maximize: <path d="M10 2h4v4M6 14H2v-4M14 2l-5 5M2 14l5-5" />,
  minimize: <path d="M13 7H9V3M3 9h4v4M9 7l5-5M7 9l-5 5" />,
  file: <><path d="M9.5 1.5H3.5v13h9V4.5z" /><polyline points="9.5 1.5 9.5 4.5 12.5 4.5" /></>,
  'angle-down': <polyline points="3.5 6 8 10.5 12.5 6" />,
  'angle-right': <polyline points="6 3.5 10.5 8 6 12.5" />,
  search: <><circle cx="7" cy="7" r="5" /><path d="M10.5 10.5L15 15" /></>,
  refresh: <><path d="M14 8a6 6 0 1 1-1.8-4.3" /><polyline points="14 1.5 14 4.5 11 4.5" /></>,
};

interface IconProps {
  name: IconName;
  size?: number;
  className?: string;
  title?: string;
}

const Icon: React.FC<IconProps> = ({ name, size = 16, className, title }) => (
  <svg
    className={`icon ${className ?? ''}`.trim()}
    width={size}
    height={size}
    viewBox="0 0 16 16"
    fill="none"
    stroke="currentColor"
    strokeWidth={2}
    strokeLinecap="round"
    strokeLinejoin="round"
    role={title ? 'img' : undefined}
    aria-hidden={title ? undefined : true}
    style={{ flexShrink: 0, verticalAlign: 'text-bottom' }}
  >
    {title && <title>{title}</title>}
    {paths[name]}
  </svg>
);

export default Icon;
