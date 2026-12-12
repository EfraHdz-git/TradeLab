import React from 'react';

// 16px line icon for the floor music toggle (common/Icon has no music glyph).
const MusicIcon: React.FC<{ muted: boolean }> = ({ muted }) => (
  <svg width={16} height={16} viewBox="0 0 16 16" fill="none" stroke="currentColor"
    strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
    <path d="M6 12V3l8-1.5v9" />
    <circle cx="4" cy="12" r="2" />
    <circle cx="12" cy="10.5" r="2" />
    {muted && <path d="M1.5 1.5l13 13" />}
  </svg>
);

export default MusicIcon;
