export interface MonitorPosition {
  tradeId: number;
  instrument: string;
  direction: string;
  model: string;
  entryPrice: number;
  currentPrice: number;
  currentPL: number;
  rValue: number;
  currentR: number;
  tier: number;
  maxProfit: number;
  protectedProfit: number;
  stopLevel: number;
  size: number;
  duration: string;
  entryTime: string;
  tier1ThresholdR: number;
  exitMode?: string;       // "DynamicStop" or "FixedTP"
  takeProfitR?: number;    // TP target in R (for FixedTP mode)
  // DCA-specific (undefined for non-DCA)
  dcaGroupId?: number;
  dcaEntriesFilled?: number;
  dcaMaxEntries?: number;
  dcaStatus?: string;
  dcaDropR?: number;
  dcaNextTriggerR?: number;
  dcaHardStopR?: number;
  dcaStopProximityR?: number;
}

// A DCA group card aggregates multiple DCA entries into one display unit
export interface DcaGroupCard {
  groupId: number;
  instrument: string;
  direction: string;
  model: string;
  avgEntryPrice: number;
  currentPrice: number;
  groupPL: number;
  groupRValue: number;
  groupCurrentR: number;
  tier: number;
  tier1ThresholdR: number;
  exitMode: string;
  takeProfitR?: number;
  protectedProfit: number;
  stopLevel: number;
  totalSize: number;
  duration: string;
  entryTime: string;
  dcaEntriesFilled: number;
  dcaMaxEntries: number;
  dcaStatus: string;
  dcaDropR?: number;
  dcaNextTriggerR?: number;
  dcaHardStopR?: number;
  dcaStopProximityR?: number;
  entries: MonitorPosition[];
}

export interface BlockedSignal {
  timestamp: string;
  model: string;
  instrument: string;
  direction: string;
  eventType: string;
  score: number;
  reason: string;
}

export interface MonitorSnapshot {
  timestamp: string;
  totalPositions: number;
  totalPL: number;
  positions: MonitorPosition[];
  blockedSignals: BlockedSignal[];
}

// Cycle summary (broadcast after each 15-min trading cycle)
export interface CycleModelResult {
  modelName: string;
  checked: boolean;
  tradesEntered: number;
}

export interface CycleSummaryEvent {
  timestamp: string;
  cycleTime: string;
  isHourlyCycle: boolean;
  candlesFetched: boolean;
  success: boolean;
  models: CycleModelResult[];
  summaryText: string;
}

// NatGasAgent discovery-signal row from agent_signals table
export interface AgentSignal {
  signalId: string;
  generatedAt: string;
  instrument: string;
  timeframe: string;
  candleCloseAt: string;
  action: 'TRADE' | 'PASS' | string;
  direction: 'BUY' | 'SELL' | null;
  setupType: string | null;
  entryPrice: number | null;
  stopPrice: number | null;
  targetPrice: number | null;
  positionSize: number | null;
  confidence: number | null;
  reasoning: string | null;
  toolsUsed: number | null;
  latencyMs: number | null;
  failOpen: boolean;
  reviewerReviewId: string | null;
  reviewerVerdict: 'ALLOW' | 'BLOCK' | null;
  reviewerReasoning: string | null;
  placed: boolean;
  tradeId: number | null;
  placementError: string | null;
  tradeOutcome: string | null;   // WIN | LOSS | BREAKEVEN | BLOCKED | NO_TRADE | null
  pnlUsd: number | null;
  outcomeWrittenAt: string | null;
}

// Agent verdict row from analyst_reviews table
export interface AnalystReview {
  reviewId: string;
  strategy: string;
  instrument: string;
  direction: string;
  verdict: 'ALLOW' | 'BLOCK' | string;
  confidence: number | null;
  reasoning: string | null;
  redFlags: string[];
  greenFlags: string[];
  triggeredAt: string;
  createdAt: string;
  latencyMs: number | null;
  toolsUsed: number | null;
  failOpen: boolean;
  matchedTradeId: number | null;
  tradeOutcome: string | null;   // WIN | LOSS | BREAKEVEN | BLOCKED | NO_TRADE | null
  pnlUsd: number | null;
  outcomeWrittenAt: string | null;
}
