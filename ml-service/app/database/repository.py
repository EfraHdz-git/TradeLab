"""
Database repository for fetching training data
"""
import pandas as pd
import pyodbc
import logging
from typing import Optional

logger = logging.getLogger(__name__)


class TradeRepository:
    """Repository for accessing trade data from SQL Server"""

    def __init__(self, connection_string: str):
        self.connection_string = connection_string

    def get_connection(self):
        """Create and return a database connection"""
        return pyodbc.connect(self.connection_string)

    def fetch_backtest_trades(
        self,
        backtest_run_id: Optional[int] = None,
        timeframe: Optional[str] = None
    ) -> pd.DataFrame:
        """
        Fetch backtest trade data for training

        Args:
            backtest_run_id: Optional specific backtest run to fetch
            timeframe: Optional timeframe filter (HOUR, MINUTE_15, etc.)

        Returns:
            DataFrame with trade data including indicators and outcomes
        """
        logger.info(f"Fetching backtest trades (run_id={backtest_run_id}, timeframe={timeframe})")

        query = """
            SELECT
                bt.trade_id as trade_number,
                bt.direction,
                bt.entry_time,
                bt.entry_price,
                bt.entry_reason,
                bt.entry_ema9,
                bt.entry_ema21,
                bt.entry_ema50,
                bt.entry_rsi,
                bt.entry_atr,
                bt.entry_bb_upper,
                bt.entry_bb_middle,
                bt.entry_bb_lower,
                bt.entry_bb_width,
                bt.entry_macd,
                bt.entry_macd_signal,
                bt.entry_macd_histogram,
                bt.entry_adx,
                ISNULL(bt.entry_volume, 0) as entry_volume,
                ISNULL(bt.entry_volume_sma, 0) as entry_volume_sma,
                ISNULL(bt.entry_volume_ratio, 0) as entry_volume_ratio,
                bt.exit_time,
                bt.exit_price,
                bt.exit_reason,
                bt.profit_loss,
                bt.size,
                DATEPART(HOUR, bt.entry_time) as hour_of_day,
                DATEPART(WEEKDAY, bt.entry_time) as day_of_week,
                CASE WHEN bt.profit_loss > 0 THEN 1 ELSE 0 END as is_winner,
                br.resolution,
                br.epic
            FROM backtest_trades bt
            INNER JOIN backtest_runs br ON bt.backtest_id = br.backtest_id
            WHERE bt.exit_time IS NOT NULL
              AND bt.profit_loss IS NOT NULL
              AND bt.entry_ema9 IS NOT NULL
              AND bt.entry_ema21 IS NOT NULL
              AND bt.entry_ema50 IS NOT NULL
              AND bt.entry_rsi IS NOT NULL
              AND bt.ml_approved IS NULL  -- Only non-ML-influenced trades
        """

        # Add optional filters
        params = []
        if backtest_run_id is not None:
            query += " AND br.backtest_id = ?"
            params.append(backtest_run_id)

        if timeframe is not None:
            query += " AND br.resolution = ?"
            params.append(timeframe)

        query += " ORDER BY bt.entry_time"

        conn = self.get_connection()

        if params:
            df = pd.read_sql(query, conn, params=params)
        else:
            df = pd.read_sql(query, conn)

        conn.close()

        logger.info(f"Fetched {len(df)} backtest trades")

        if len(df) == 0:
            logger.warning("No backtest training data available")

        return df

    def get_backtest_run_info(self, backtest_run_id: int) -> dict:
        """Get information about a specific backtest run"""
        query = """
            SELECT
                backtest_id,
                epic,
                resolution,
                strategy_id,
                start_date,
                end_date,
                initial_balance,
                final_balance,
                total_trades,
                winning_trades,
                losing_trades
            FROM backtest_runs
            WHERE backtest_id = ?
        """

        conn = self.get_connection()
        df = pd.read_sql(query, conn, params=[backtest_run_id])
        conn.close()

        if len(df) == 0:
            raise ValueError(f"Backtest run {backtest_run_id} not found")

        return df.iloc[0].to_dict()

    def log_training_results(
        self,
        model_version: str,
        model_type: str,
        n_samples: int,
        n_train: int,
        n_test: int,
        test_accuracy: float,
        cv_accuracy: float,
        win_rate: float,
        feature_count: int,
        training_duration_seconds: Optional[float] = None,
        notes: Optional[str] = None
    ) -> int:
        """
        Log training results to ml_training_log table

        Args:
            model_version: Model version identifier (e.g., '20251105_143000')
            model_type: Model type (e.g., 'random_forest', 'xgboost', 'neural_network', 'ensemble')
            n_samples: Total number of samples
            n_train: Number of training samples
            n_test: Number of test samples
            test_accuracy: Test set accuracy
            cv_accuracy: Cross-validation accuracy
            win_rate: Win rate in the dataset
            feature_count: Number of features used
            training_duration_seconds: Optional training duration
            notes: Optional notes about the training

        Returns:
            log_id of the inserted record
        """
        logger.info(f"Logging training results for {model_type} version {model_version}")

        query = """
            INSERT INTO ml_training_log (
                model_version,
                model_type,
                training_date,
                n_samples,
                n_train,
                n_test,
                test_accuracy,
                cv_accuracy,
                win_rate,
                training_duration_seconds,
                feature_count,
                notes
            )
            VALUES (?, ?, GETDATE(), ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """

        conn = self.get_connection()
        cursor = conn.cursor()

        cursor.execute(
            query,
            model_version,
            model_type,
            n_samples,
            n_train,
            n_test,
            test_accuracy,
            cv_accuracy,
            win_rate,
            training_duration_seconds,
            feature_count,
            notes
        )

        # Get the inserted log_id
        cursor.execute("SELECT @@IDENTITY")
        log_id = cursor.fetchone()[0]

        conn.commit()
        cursor.close()
        conn.close()

        logger.info(f"Training log created with ID: {log_id}")

        return int(log_id)

    def fetch_exit_training_data(
        self,
        backtest_run_id: int
    ) -> pd.DataFrame:
        """
        Fetch exit prediction training data from data collection backtest

        Labels trades where we held losing positions to see recovery potential:
        - HOLD_WAS_GOOD (1): Trades that recovered to profit (timeout_recovered, or exited with profit)
        - EXIT_WAS_CORRECT (0): Trades that didn't recover (timeout_still_losing, max_loss_no_recovery)

        Args:
            backtest_run_id: Backtest run ID (should be data collection strategy backtest)

        Returns:
            DataFrame with exit state features and recovery labels
        """
        logger.info(f"Fetching exit training data from backtest {backtest_run_id}")

        query = """
            SELECT
                bt.trade_id,
                bt.direction,
                bt.entry_time,
                bt.entry_price,
                bt.entry_reason,
                bt.entry_rsi,

                -- Current trade state (at decision point)
                bt.profit_loss as current_pl_mxn,
                bt.max_drawdown,
                bt.max_profit_reached,
                DATEDIFF(HOUR, bt.entry_time, bt.exit_time) as loss_duration_hours,

                -- Calculate loss velocity (MXN per hour)
                CASE
                    WHEN DATEDIFF(HOUR, bt.entry_time, bt.exit_time) > 0
                    THEN ABS(bt.max_drawdown) / CAST(DATEDIFF(HOUR, bt.entry_time, bt.exit_time) AS DECIMAL(10,2))
                    ELSE 0
                END as loss_velocity,

                -- Exit technical state
                bt.exit_price,
                bt.exit_rsi,
                bt.exit_ema9,
                bt.exit_ema21,
                bt.exit_ema50,
                bt.exit_atr,
                bt.exit_bb_upper,
                bt.exit_bb_middle,
                bt.exit_bb_lower,
                bt.exit_bb_width,
                bt.exit_macd,
                bt.exit_macd_signal,
                bt.exit_macd_histogram,
                bt.exit_adx,

                -- Exit reason and outcome
                bt.exit_reason,
                bt.profit_loss as final_pl,

                -- Label: Did holding pay off?
                CASE
                    -- HOLD was good: Trade recovered to profit or small loss
                    WHEN bt.exit_reason IN ('data_timeout_recovered', 'quick_profit', 'trailing_stop', 'ema21_cross_down', 'ema21_cross_up')
                        THEN 1
                    -- EXIT was correct: Trade hit max loss or timed out still losing
                    WHEN bt.exit_reason IN ('data_timeout_still_losing', 'data_max_loss_no_recovery', 'data_flash_crash')
                        THEN 0
                    -- Ambiguous exits (breakeven) - exclude from training
                    ELSE NULL
                END as should_hold

            FROM backtest_trades bt
            INNER JOIN backtest_runs br ON bt.backtest_id = br.backtest_id
            WHERE br.backtest_id = ?
              AND bt.exit_time IS NOT NULL
              AND bt.profit_loss IS NOT NULL
              -- Only include trades where we have exit technical data
              AND bt.exit_rsi IS NOT NULL
              AND bt.exit_ema9 IS NOT NULL
              AND bt.exit_ema21 IS NOT NULL
              AND bt.exit_ema50 IS NOT NULL
              -- Only labeled examples (exclude ambiguous breakeven exits)
              AND bt.exit_reason IN (
                  'data_timeout_recovered', 'quick_profit', 'trailing_stop',
                  'ema21_cross_down', 'ema21_cross_up',
                  'data_timeout_still_losing', 'data_max_loss_no_recovery', 'data_flash_crash'
              )
            ORDER BY bt.entry_time
        """

        conn = self.get_connection()
        df = pd.read_sql(query, conn, params=[backtest_run_id])
        conn.close()

        logger.info(f"Fetched {len(df)} labeled exit examples")

        if len(df) > 0:
            # Log label distribution
            hold_count = df['should_hold'].sum()
            exit_count = len(df) - hold_count
            logger.info(f"Label distribution: HOLD={hold_count} ({hold_count/len(df)*100:.1f}%), EXIT={exit_count} ({exit_count/len(df)*100:.1f}%)")
        else:
            logger.warning("No exit training data available")

        return df

    def fetch_snapshot_exit_training_data(
        self,
        backtest_run_id: int
    ) -> pd.DataFrame:
        """
        Fetch exit prediction training data from snapshot table

        Each row is a snapshot at a specific P/L checkpoint during a losing trade.
        Label: Did trade eventually recover to profit from THIS checkpoint?

        Args:
            backtest_run_id: Backtest run ID (should be data collection strategy backtest)

        Returns:
            DataFrame with snapshot features and recovery labels
        """
        logger.info(f"Fetching snapshot exit training data from backtest {backtest_run_id}")

        query = """
            SELECT
                s.snapshot_id,
                s.trade_id,
                s.backtest_id,
                s.direction,
                s.entry_price,
                s.entry_reason,

                -- Snapshot state (current state when decision needed)
                s.snapshot_profit_loss as current_pl_mxn,
                s.snapshot_max_drawdown as max_drawdown,
                s.time_in_trade_hours as loss_duration_hours,
                s.snapshot_time,

                -- Calculate loss velocity from snapshot data
                CASE
                    WHEN s.time_in_trade_hours > 0
                    THEN ABS(s.snapshot_profit_loss) / CAST(s.time_in_trade_hours AS DECIMAL(10,2))
                    ELSE 0
                END as loss_velocity,

                -- Snapshot technical indicators (at checkpoint)
                s.snapshot_rsi as exit_rsi,
                s.snapshot_ema9 as exit_ema9,
                s.snapshot_ema21 as exit_ema21,
                s.snapshot_ema50 as exit_ema50,
                s.snapshot_atr as exit_atr,
                s.snapshot_adx as exit_adx,
                s.snapshot_macd as exit_macd,
                s.snapshot_macd_signal as exit_macd_signal,
                s.snapshot_macd_histogram as exit_macd_histogram,
                s.snapshot_bb_upper as exit_bb_upper,
                s.snapshot_bb_middle as exit_bb_middle,
                s.snapshot_bb_lower as exit_bb_lower,
                s.snapshot_bb_width as exit_bb_width,
                s.snapshot_price as exit_price,
                s.snapshot_volume as exit_volume,
                s.snapshot_volume_sma as exit_volume_sma,
                s.snapshot_volume_ratio as exit_volume_ratio,

                -- Entry context (use snapshot RSI as proxy for entry_rsi)
                ISNULL(s.snapshot_rsi, 50) as entry_rsi,

                -- Recovery tracking (crucial for label)
                -- If trade was green before this checkpoint, it had recovered before
                CASE
                    WHEN s.final_profit_loss > 0 OR s.did_recover_to_green = 1 THEN s.final_profit_loss
                    ELSE 0
                END as max_profit_reached,

                -- LABELS (the target variable)
                s.did_recover_to_green as should_hold,
                s.recovery_time_hours,
                s.final_profit_loss,
                s.final_exit_reason as exit_reason

            FROM backtest_trade_snapshots s
            WHERE s.backtest_id = ?
              AND s.did_recover_to_green IS NOT NULL  -- Only labeled snapshots (trade has completed)
              AND s.snapshot_profit_loss < 0  -- Only red checkpoints (losing positions)
              AND s.snapshot_rsi IS NOT NULL
              AND s.snapshot_ema9 IS NOT NULL
              AND s.snapshot_ema21 IS NOT NULL
              AND s.snapshot_ema50 IS NOT NULL
            ORDER BY s.snapshot_time
        """

        conn = self.get_connection()
        df = pd.read_sql(query, conn, params=[backtest_run_id])
        conn.close()

        logger.info(f"Fetched {len(df)} snapshot examples from backtest {backtest_run_id}")

        if len(df) > 0:
            # Log label distribution
            hold_count = int(df['should_hold'].sum())
            exit_count = len(df) - hold_count
            recovery_rate = hold_count / len(df) * 100
            logger.info(f"Recovery rate: HOLD={hold_count} ({recovery_rate:.1f}%), EXIT={exit_count} ({100-recovery_rate:.1f}%)")

            # Log distribution by checkpoint depth
            logger.info("Recovery rate by loss depth:")
            for checkpoint in [-0.05, -0.10, -0.25, -0.50, -0.75, -1.00, -1.50]:
                subset = df[(df['current_pl_mxn'] >= checkpoint - 0.03) & (df['current_pl_mxn'] <= checkpoint + 0.03)]
                if len(subset) > 0:
                    subset_recovery = subset['should_hold'].mean() * 100
                    logger.info(f"  At ${checkpoint:.2f}: {len(subset)} samples, {subset_recovery:.1f}% recovery rate")
        else:
            logger.warning("No snapshot exit training data available - table may be empty or backtest incomplete")

        return df

    def fetch_profit_reversal_training_data(
        self,
        backtest_run_id: int
    ) -> pd.DataFrame:
        """
        Fetch profit reversal training data from snapshot table (NEW APPROACH)

        Returns profitable snapshots with forward-looking reversal labels.
        This eliminates hindsight bias by capturing state at EVERY profitable candle,
        not just retrospectively-identified peaks.

        Labels come from snapshot table:
        - HOLD (0): Snapshot where profit does NOT reverse in next 5 candles (is_reversing_next_5 = 0)
        - EXIT (1): Snapshot where profit DOES reverse in next 5 candles (is_reversing_next_5 = 1)

        Args:
            backtest_run_id: Backtest run ID

        Returns:
            DataFrame with snapshot indicators and forward-looking reversal labels
        """
        logger.info(f"Fetching profit reversal training data from snapshots (backtest {backtest_run_id})")

        query = """
            SELECT
                s.trade_id,
                s.snapshot_type,
                s.snapshot_time,

                -- Snapshot indicators (captured at this moment)
                s.snapshot_price,
                s.snapshot_rsi,
                s.snapshot_ema9,
                s.snapshot_ema21,
                s.snapshot_ema50,
                s.snapshot_atr,
                s.snapshot_adx,
                s.snapshot_macd,
                s.snapshot_macd_signal,
                s.snapshot_macd_histogram,
                s.snapshot_bb_upper,
                s.snapshot_bb_middle,
                s.snapshot_bb_lower,
                s.snapshot_bb_width,
                s.snapshot_volume,
                s.snapshot_volume_sma,
                s.snapshot_volume_ratio,

                -- Profit at this snapshot
                s.snapshot_profit_loss,
                s.snapshot_profit_loss_percent,
                s.snapshot_max_drawdown,

                -- Trade context
                s.direction,
                s.entry_price,
                s.entry_reason,
                s.price_distance_from_ema21_percent,
                s.rsi_direction,
                s.macd_trend,

                -- Forward-looking reversal labels (calculated post-backtest)
                s.profit_change_next_3_candles,
                s.profit_change_next_5_candles,
                s.is_reversing_next_3,
                s.is_reversing_next_5,

                -- Additional context
                br.resolution as timeframe

            FROM backtest_trade_snapshots s
            INNER JOIN backtest_runs br ON s.backtest_id = br.backtest_id
            WHERE s.backtest_id = ?
              AND s.snapshot_type = 'profitable'  -- Only profitable snapshots
              AND s.is_reversing_next_5 IS NOT NULL  -- Ensure label exists
            ORDER BY s.snapshot_time
        """

        conn = self.get_connection()
        df = pd.read_sql(query, conn, params=[backtest_run_id])
        conn.close()

        logger.info(f"Fetched {len(df)} profitable snapshots with reversal labels")

        if len(df) > 0:
            # Log reversal distribution
            not_reversing = (df['is_reversing_next_5'] == 0).sum()
            reversing = (df['is_reversing_next_5'] == 1).sum()
            logger.info(f"Reversal distribution: NOT reversing (HOLD)={not_reversing} ({not_reversing/len(df)*100:.1f}%), Reversing (EXIT)={reversing} ({reversing/len(df)*100:.1f}%)")

            # Log unique trades
            unique_trades = df['trade_id'].nunique()
            logger.info(f"Snapshots represent {unique_trades} unique trades (avg {len(df)/unique_trades:.1f} snapshots per trade)")
        else:
            logger.warning("No profit reversal training data available. Make sure to run a backtest with Strategy 13 (NaturalGasTunnelDataCollectorStrategy) first.")

        return df
