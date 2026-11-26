import { MonitorPosition } from '../../../types/monitor.types';
import { EnrichedModelStats, DaySummary } from '../hooks/useModelStats';

export type AvatarEmotionalState =
  | 'idle_typing'
  | 'alert_standing'
  | 'happy_working'
  | 'celebrating'
  | 'celebrating_big'
  | 'stressed'
  | 'stressed_heavy'
  | 'slumped'
  | 'celebrating_win';

export type IdleBehavior = 'WORKING' | 'GETTING_WATER' | 'CHATTING' | 'PRINTING' | 'GETTING_COFFEE' | 'GAMING' | 'PARTYING' | 'SLEEPING' | 'DANCING';
export type BehaviorPhase = 'AT_DESK' | 'WALKING' | 'AT_DESTINATION';

export interface IdleBehaviorState {
  behavior: IdleBehavior;
  phase: BehaviorPhase;
  currentX: number;
  currentY: number;
  waypoints: { x: number; y: number }[];
  waypointIndex: number;
  timer: number;
  nextBehaviorIn: number;
}

export type SpriteDirection = 'down' | 'left' | 'right' | 'up';

export interface AvatarState {
  modelName: string;
  displayName: string;
  emotionalState: AvatarEmotionalState;
  position: MonitorPosition | null;
  previousPosition: MonitorPosition | null;
  allPositions: MonitorPosition[];
  deskX: number;
  deskY: number;
  paletteKey: string;
  slumpedSince: number | null;
}

export interface DeskConfig {
  modelName: string;
  displayName: string;
  gridX: number;
  gridY: number;
  paletteKey: string;
}

export interface TradeDialogData {
  modelName: string;
  displayName: string;
  position: MonitorPosition | null;
  allPositions?: MonitorPosition[];
  screenX: number;
  screenY: number;
  isManager?: boolean;
  totalPL?: number;
  totalPositions?: number;
  modelStats?: EnrichedModelStats | null;
  daySummary?: DaySummary | null;
}
