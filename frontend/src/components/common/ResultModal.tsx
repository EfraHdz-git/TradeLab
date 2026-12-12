import React from 'react';
import Icon, { IconName } from './Icon';
import './Button.css';
import './ResultModal.css';

interface ResultModalProps {
  isOpen: boolean;
  onClose: () => void;
  title: string;
  variant?: 'success' | 'error' | 'warning';
  children: React.ReactNode;
}

const VARIANT_ICON: Record<'success' | 'error' | 'warning', IconName> = {
  success: 'status-positive',
  error: 'status-negative',
  warning: 'status-warning',
};

const ResultModal: React.FC<ResultModalProps> = ({
  isOpen,
  onClose,
  title,
  variant = 'success',
  children
}) => {
  if (!isOpen) return null;

  return (
    <div className="result-modal-overlay" onClick={onClose}>
      <div className="result-modal" role="dialog" aria-modal="true" onClick={(e) => e.stopPropagation()}>
        <div className={`result-modal-header ${variant}`}>
          <h2>
            <Icon name={VARIANT_ICON[variant]} className={`result-modal-icon ${variant}`} />
            <span>{title}</span>
          </h2>
          <button className="result-modal-close" onClick={onClose} aria-label="Close">
            <Icon name="close" />
          </button>
        </div>
        <div className="result-modal-body">
          {children}
        </div>
        <div className="result-modal-footer">
          <button className="btn btn-primary" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
    </div>
  );
};

export default ResultModal;
