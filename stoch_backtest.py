"""
ETH 15m Twin Stochastic Whip — 回测脚本
数据源: Binance ETH/USDT 15m K线
"""
import ccxt
import pandas as pd
import numpy as np
from datetime import datetime, timedelta

# ============================================================
# 1. 拉取 Binance ETH/USDT 15m 历史数据
# ============================================================
exchange = ccxt.okx({'enableRateLimit': True})

symbol = 'ETH/USDT'
timeframe = '15m'
days = 180  # 半年数据

now = datetime.utcnow()
since = int((now - timedelta(days=days)).timestamp() * 1000)

print(f"正在拉取 {symbol} {timeframe} 数据，最近 {days} 天...")

all_ohlcv = []
current_since = since
while True:
    batch = exchange.fetch_ohlcv(symbol, timeframe, since=current_since, limit=1000)
    if not batch:
        break
    all_ohlcv.extend(batch)
    current_since = batch[-1][0] + 1
    if batch[-1][0] >= int(now.timestamp() * 1000):
        break

df = pd.DataFrame(all_ohlcv, columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'])
df['timestamp'] = pd.to_datetime(df['timestamp'], unit='ms')
df = df.drop_duplicates(subset='timestamp').sort_values('timestamp').reset_index(drop=True)

print(f"共获取 {len(df)} 根 K线，时间范围: {df['timestamp'].iloc[0]} ~ {df['timestamp'].iloc[-1]}")

# ============================================================
# 2. 计算指标
# ============================================================
stoch_length = 14
k_smooth = 3
d_smooth = 3
ema_length = 100
oversold = 40
overbought = 60
trend_buffer = 0.92
stop_loss_pct = 0.015  # 1.5%
take_profit_pct = 0.04  # 4.0%
fee_rate = 0.0004  # Binance taker 0.04%

# Stochastic %K and %D
low_min = df['low'].rolling(stoch_length).min()
high_max = df['high'].rolling(stoch_length).max()
raw_k = 100 * (df['close'] - low_min) / (high_max - low_min)
k_line = raw_k.rolling(k_smooth).mean()
d_line = k_line.rolling(d_smooth).mean()
ema = df['close'].rolling(ema_length).mean()

df['k'] = k_line
df['d'] = d_line
df['ema'] = ema

# 交叉信号
df['cross_up'] = (df['k'] > df['d']) & (df['k'].shift(1) <= df['d'].shift(1))
df['cross_dn'] = (df['k'] < df['d']) & (df['k'].shift(1) >= df['d'].shift(1))

# 入场条件
df['long_sig'] = df['cross_up'] & (df['k'] < oversold) & (df['close'] > df['ema'] * trend_buffer)
df['short_sig'] = df['cross_dn'] & (df['k'] > overbought) & (df['close'] < df['ema'] * (2 - trend_buffer))

# ============================================================
# 3. 回测引擎
# ============================================================
initial_capital = 10000.0
capital = initial_capital
position = 0  # 0=空仓, 1=多仓, -1=空仓
entry_price = 0.0
stop_price = 0.0
target_price = 0.0
trades = []

for i in range(ema_length + stoch_length + d_smooth, len(df)):
    row = df.iloc[i]
    c = row['close']

    # 检查持仓中的止损止盈
    if position == 1:
        if row['low'] <= stop_price:
            pnl_pct = (stop_price / entry_price - 1)
            pnl_pct -= fee_rate  # 平仓手续费
            capital *= (1 + pnl_pct)
            trades.append({'type': 'long', 'entry': entry_price, 'exit': stop_price, 'pnl_pct': pnl_pct, 'reason': 'stop_loss',
                           'time': row['timestamp']})
            position = 0
        elif row['high'] >= target_price:
            pnl_pct = (target_price / entry_price - 1)
            pnl_pct -= fee_rate
            capital *= (1 + pnl_pct)
            trades.append({'type': 'long', 'entry': entry_price, 'exit': target_price, 'pnl_pct': pnl_pct, 'reason': 'take_profit',
                           'time': row['timestamp']})
            position = 0

    elif position == -1:
        if row['high'] >= stop_price:
            pnl_pct = (entry_price / stop_price - 1)
            pnl_pct -= fee_rate
            capital *= (1 + pnl_pct)
            trades.append({'type': 'short', 'entry': entry_price, 'exit': stop_price, 'pnl_pct': pnl_pct, 'reason': 'stop_loss',
                           'time': row['timestamp']})
            position = 0
        elif row['low'] <= target_price:
            pnl_pct = (entry_price / target_price - 1)
            pnl_pct -= fee_rate
            capital *= (1 + pnl_pct)
            trades.append({'type': 'short', 'entry': entry_price, 'exit': target_price, 'pnl_pct': pnl_pct, 'reason': 'take_profit',
                           'time': row['timestamp']})
            position = 0

    # 开仓信号
    if position == 0:
        if row['long_sig']:
            entry_price = c
            stop_price = c * (1 - stop_loss_pct)
            target_price = c * (1 + take_profit_pct)
            capital *= (1 - fee_rate)  # 开仓手续费
            position = 1
        elif row['short_sig']:
            entry_price = c
            stop_price = c * (1 + stop_loss_pct)
            target_price = c * (1 - take_profit_pct)
            capital *= (1 - fee_rate)
            position = -1

# 强制平掉最后持仓
if position != 0:
    c = df.iloc[-1]['close']
    if position == 1:
        pnl_pct = (c / entry_price - 1) - fee_rate
    else:
        pnl_pct = (entry_price / c - 1) - fee_rate
    capital *= (1 + pnl_pct)
    trades.append({'type': 'long' if position == 1 else 'short', 'entry': entry_price, 'exit': c,
                   'pnl_pct': pnl_pct, 'reason': 'force_close', 'time': df.iloc[-1]['timestamp']})

# ============================================================
# 4. 统计结果
# ============================================================
trades_df = pd.DataFrame(trades)

total_trades = len(trades_df)
if total_trades == 0:
    print("没有产生任何交易！")
    exit()

winning = trades_df[trades_df['pnl_pct'] > 0]
losing = trades_df[trades_df['pnl_pct'] <= 0]
win_rate = len(winning) / total_trades * 100
avg_win = winning['pnl_pct'].mean() * 100 if len(winning) > 0 else 0
avg_loss = losing['pnl_pct'].mean() * 100 if len(losing) > 0 else 0
total_return = (capital / initial_capital - 1) * 100

# 最大回撤
cummax = initial_capital
peak = initial_capital
max_dd = 0
running_capital = initial_capital
for _, t in trades_df.iterrows():
    running_capital *= (1 + t['pnl_pct'])
    if running_capital > peak:
        peak = running_capital
    dd = (peak - running_capital) / peak
    if dd > max_dd:
        max_dd = dd

# 盈亏比
profit_factor = abs(winning['pnl_pct'].sum() / losing['pnl_pct'].sum()) if len(losing) > 0 and losing['pnl_pct'].sum() != 0 else float('inf')

long_trades = trades_df[trades_df['type'] == 'long']
short_trades = trades_df[trades_df['type'] == 'short']

print("\n" + "=" * 60)
print("  ETH 15m Twin Stochastic Whip — 回测结果")
print("=" * 60)
print(f"  数据范围:     {df['timestamp'].iloc[0].strftime('%Y-%m-%d')} ~ {df['timestamp'].iloc[-1].strftime('%Y-%m-%d')} ({days}天)")
print(f"  初始资金:     ${initial_capital:,.2f}")
print(f"  最终资金:     ${capital:,.2f}")
print(f"  总收益率:     {total_return:+.2f}%")
print(f"  最大回撤:     {max_dd * 100:.2f}%")
print("-" * 60)
print(f"  总交易次数:   {total_trades}")
print(f"  做多次数:     {len(long_trades)}")
print(f"  做空次数:     {len(short_trades)}")
print(f"  胜率:         {win_rate:.1f}%")
print(f"  平均盈利:     +{avg_win:.3f}%")
print(f"  平均亏损:     {avg_loss:.3f}%")
print(f"  盈亏比:       {profit_factor:.2f}")
print("-" * 60)

# 按出场原因统计
for reason in ['stop_loss', 'take_profit', 'force_close']:
    subset = trades_df[trades_df['reason'] == reason]
    if len(subset) > 0:
        print(f"  {reason:15s}: {len(subset):3d} 笔, 平均 {subset['pnl_pct'].mean()*100:+.3f}%")

# 手续费总计
total_fees = total_trades * 2 * fee_rate * initial_capital  # 粗略估算
print(f"  估算手续费:   ${total_fees:,.2f} (按初始资金)")
print("=" * 60)

# 最近10笔交易
print("\n最近 10 笔交易:")
print(trades_df[['time', 'type', 'entry', 'exit', 'pnl_pct', 'reason']].tail(10).to_string(index=False))
