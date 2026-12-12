// Single source for the side navigation and the breadcrumbs.
export interface NavItem {
  to: string;
  label: string;
}

export interface NavSection {
  title: string;
  items: NavItem[];
}

export const NAV_SECTIONS: NavSection[] = [
  {
    title: 'Trading',
    items: [
      { to: '/monitor', label: 'Live monitor' },
      { to: '/manual-trading', label: 'Manual trading' },
      { to: '/trading-floor', label: 'Trading floor' },
    ],
  },
  {
    title: 'Analysis',
    items: [
      { to: '/historical', label: 'Trade history' },
      { to: '/analytics', label: 'Analytics' },
      { to: '/advisor', label: 'Advisor' },
      { to: '/llm', label: 'LLM scout' },
    ],
  },
  {
    title: 'Backtesting',
    items: [
      { to: '/backtests', label: 'Backtest results' },
      { to: '/run-backtest', label: 'Run backtest' },
      { to: '/fetch-data', label: 'Market data' },
    ],
  },
  {
    title: 'Administration',
    items: [
      { to: '/fund', label: 'Fund management' },
      { to: '/configuration', label: 'Configuration' },
    ],
  },
];

export const findNavLocation = (pathname: string) => {
  for (const section of NAV_SECTIONS) {
    const item = section.items.find(i => i.to === pathname);
    if (item) return { section: section.title, item };
  }
  return null;
};
