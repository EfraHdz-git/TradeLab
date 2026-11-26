export type TimePeriod = 'today' | 'this_week' | 'this_month' | 'all_time' | 'custom';

export interface ModelStats {
  totalTrades: number;
  totalPL: number;
  totalLosses: number;
  wins: number;
  losses: number;
  winRate: number;
  avgPerWin: number;
  avgPerLoss: number;
  profitFactor: number;
  largestWin: number;
  largestLoss: number;
  totalWinAmount: number;
  totalLossAmount: number;
  avgReturnPerTrade: number;
  expectancy: number;
  riskRewardRatio: number;
  totalWinHoldingTime: number;
  totalLossHoldingTime: number;
  totalHoldingTime: number;
  avgHoldingTimeWins: number;
  avgHoldingTimeLosses: number;
  avgHoldingTimeAll: number;
  avgReturnPerUnit: number;
  avgWinPerUnit: number;
  avgLossPerUnit: number;
}

export type ModelStatsMap = Record<string, ModelStats>;

export interface AccountOverviewData {
  initialCapital: number;
  currentBalance: number;
  netPL: number;
  returnPct: number;
  totalTrades: number;
  wins: number;
  losses: number;
  winRate: number;
  navPerUnit?: number;
}

export interface InvestorShare {
  name: string;
  ownershipPct: number;
  netInvested: number;
  unitsOwned: number;
  currentValue: number;
  profitLoss: number;
  returnPct: number;
}

export interface OpenPosition {
  trade_id: number | string;
  model: string;
  instrument: string;
  direction: string;
  entry_price: number;
  entry_time: string;
  size: number;
  duration: string;
}

export interface DateRange {
  from: string;
  to: string;
}
