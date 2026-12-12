import React, { useEffect, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import Navbar from '../Navbar/Navbar';
import SideNav from './SideNav';
import { findNavLocation } from './navItems';
import Icon from '../common/Icon';
import './Layout.css';

interface LayoutProps {
  children: React.ReactNode;
}

const DESKTOP_QUERY = '(min-width: 1024px)';

const Layout: React.FC<LayoutProps> = ({ children }) => {
  const location = useLocation();
  const isDesktop = () => window.matchMedia(DESKTOP_QUERY).matches;
  const [sideNavOpen, setSideNavOpen] = useState(isDesktop);
  const here = findNavLocation(location.pathname);

  useEffect(() => {
    const mq = window.matchMedia(DESKTOP_QUERY);
    const onChange = (e: MediaQueryListEvent) => setSideNavOpen(e.matches);
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  // On mobile the side nav is an overlay drawer: close it after navigating.
  const handleNavigate = () => {
    if (!isDesktop()) setSideNavOpen(false);
  };

  return (
    <div className="layout">
      <Navbar onToggleSideNav={() => setSideNavOpen(o => !o)} />
      <div className={`layout-body ${sideNavOpen ? 'nav-open' : ''}`}>
        <SideNav open={sideNavOpen} onNavigate={handleNavigate} />
        {sideNavOpen && <div className="sidenav-scrim" onClick={() => setSideNavOpen(false)} />}
        <main className="layout-content">
          {here && (
            <nav className="breadcrumbs" aria-label="Breadcrumbs">
              <Link to="/monitor">TradeLab</Link>
              <Icon name="angle-right" size={12} />
              <span>{here.section}</span>
              <Icon name="angle-right" size={12} />
              <span className="breadcrumbs-current">{here.item.label}</span>
            </nav>
          )}
          {children}
        </main>
      </div>
    </div>
  );
};

export default Layout;
