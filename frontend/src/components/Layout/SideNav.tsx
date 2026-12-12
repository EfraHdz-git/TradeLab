import React from 'react';
import { NavLink } from 'react-router-dom';
import { NAV_SECTIONS } from './navItems';

interface SideNavProps {
  open: boolean;
  onNavigate: () => void;
}

const SideNav: React.FC<SideNavProps> = ({ open, onNavigate }) => (
  <nav className={`sidenav ${open ? 'open' : ''}`} aria-label="Main navigation">
    <div className="sidenav-header">TradeLab</div>
    {NAV_SECTIONS.map(section => (
      <div className="sidenav-section" key={section.title}>
        <div className="sidenav-section-title">{section.title}</div>
        <ul>
          {section.items.map(item => (
            <li key={item.to}>
              <NavLink
                to={item.to}
                end
                className={({ isActive }) => `sidenav-link ${isActive ? 'active' : ''}`}
                onClick={onNavigate}
              >
                {item.label}
              </NavLink>
            </li>
          ))}
        </ul>
      </div>
    ))}
  </nav>
);

export default SideNav;
