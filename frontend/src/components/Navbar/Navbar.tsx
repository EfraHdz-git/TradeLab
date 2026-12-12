import React from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { authService } from '../../services/authService';
import { useTheme } from '../../context/ThemeContext';
import Icon from '../common/Icon';
import './Navbar.css';

interface NavbarProps {
  onToggleSideNav: () => void;
}

// Top navigation bar: dark in both themes, like the AWS console header.
const Navbar: React.FC<NavbarProps> = ({ onToggleSideNav }) => {
  const navigate = useNavigate();
  const { theme, toggleTheme } = useTheme();

  const handleLogout = () => {
    authService.logout();
    navigate('/login');
  };

  return (
    <header className="topnav">
      <button className="topnav-icon-btn" onClick={onToggleSideNav} aria-label="Toggle navigation">
        <Icon name="menu" />
      </button>
      <Link to="/monitor" className="topnav-brand">
        <svg width="20" height="20" viewBox="0 0 16 16" fill="none" stroke="currentColor"
          strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
          <polyline points="1.5 11.5 5.5 7 8.5 9.5 14.5 3.5" />
          <polyline points="10.5 3.5 14.5 3.5 14.5 7.5" />
        </svg>
        <span>TradeLab</span>
      </Link>
      <div className="topnav-spacer" />
      <button
        className="topnav-icon-btn"
        onClick={toggleTheme}
        aria-label={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
        title={theme === 'dark' ? 'Light mode' : 'Dark mode'}
      >
        <Icon name={theme === 'dark' ? 'sun' : 'moon'} />
      </button>
      <span className="topnav-divider" />
      <button className="topnav-text-btn" onClick={handleLogout}>
        <Icon name="user" />
        <span>Sign out</span>
      </button>
    </header>
  );
};

export default Navbar;
