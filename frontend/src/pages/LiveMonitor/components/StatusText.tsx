import React from 'react';
import Icon, { IconName } from '../../../components/common/Icon';

export type StatusType = 'success' | 'error' | 'warning' | 'info' | 'stopped' | 'pending';

const ICONS: Record<StatusType, IconName> = {
  success: 'status-positive',
  error: 'status-negative',
  warning: 'status-warning',
  info: 'status-info',
  stopped: 'status-pending',
  pending: 'status-pending',
};

/** ENUM_VALUE -> "Enum value" (sentence case for status labels). */
export const toLabel = (value: string): string => {
  const s = value.replace(/_/g, ' ').toLowerCase();
  return s.charAt(0).toUpperCase() + s.slice(1);
};

/** Placeholder for empty table cells. */
export const EMPTY = '-';

/** Cloudscape-style status indicator: 16px icon + text in the status color. */
const StatusText: React.FC<{ type: StatusType; children: React.ReactNode; title?: string }> = ({ type, children, title }) => (
  <span className={`status-indicator ${type === 'pending' ? 'stopped' : type}`} title={title}>
    <Icon name={ICONS[type]} />
    {children}
  </span>
);

/** Trade outcome (WIN / LOSS / ...) as a status indicator. */
export const OutcomeStatus: React.FC<{ outcome: string | null }> = ({ outcome }) => {
  if (!outcome) return <StatusText type="pending">Pending</StatusText>;
  const type: StatusType =
    outcome === 'WIN' ? 'success'
      : outcome === 'LOSS' ? 'error'
      : outcome === 'BLOCKED' ? 'info'
      : 'stopped';
  return <StatusText type={type}>{toLabel(outcome)}</StatusText>;
};

/** BUY / SELL as colored text. */
export const Direction: React.FC<{ value: string | null | undefined }> = ({ value }) =>
  value
    ? <span className={`dir-tag ${value === 'BUY' ? 'dir-buy' : 'dir-sell'}`}>{toLabel(value)}</span>
    : <span className="dim">{EMPTY}</span>;

/** Row expand chevron. */
export const Chevron: React.FC<{ expanded: boolean }> = ({ expanded }) => (
  <Icon name={expanded ? 'angle-down' : 'angle-right'} />
);

export default StatusText;
