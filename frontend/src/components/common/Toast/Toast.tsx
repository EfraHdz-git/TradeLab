import React from 'react';
import { ToastProps } from '../../../types/ui.types';
import Icon, { IconName } from '../Icon';
import './Toast.css';

const ICONS: Record<string, IconName> = {
  success: 'status-positive',
  error: 'status-negative',
  warning: 'status-warning',
  info: 'status-info',
};

const Toast: React.FC<ToastProps> = ({ toast, onClose }) => (
  <div className={`toast toast-${toast.type}`} role="status">
    <Icon name={ICONS[toast.type] ?? 'status-info'} />
    <div className="toast-message">{toast.message}</div>
    <button className="toast-close" onClick={() => onClose(toast.id)} aria-label="Dismiss">
      <Icon name="close" />
    </button>
  </div>
);

export default Toast;
