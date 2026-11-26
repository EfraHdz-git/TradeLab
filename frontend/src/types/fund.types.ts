export interface FundSummary {
  totalInvestedCapital: number;
  cumulativePL: number;
  totalFundValue: number;
  totalOutstandingUnits: number;
  navPerUnit: number;
  investors: InvestorSummary[];
}

export interface InvestorSummary {
  name: string;
  totalDeposited: number;
  totalWithdrawn: number;
  netInvested: number;
  unitsOwned: number;
  currentValue: number;
  profitLoss: number;
  returnPct: number;
  ownershipPct: number;
}

export interface FundTransaction {
  id: number;
  investorName: string;
  transactionType: string;
  amount: number;
  unitsTransacted: number;
  navAtTransaction: number;
  transactionDate: string;
  notes?: string;
}

export interface DepositRequest {
  investorName: string;
  amount: number;
  notes?: string;
}

export interface WithdrawRequest {
  investorName: string;
  amount: number;
  notes?: string;
}
