"""
Paul Wei 框架回测 v3 — ETH/USDT 日线
修正仓位模型：投入5%资金 × 5x杠杆 = 25%名义仓位，单笔风险 ~0.5%
加入 ATR 止损作为安全网（Paul Wei 原框架不用止损单，但回测需要防极端行情）
"""
import ccxt
import pandas as pd
import numpy as np
from datetime import datetime, timedelta, timezone

# ============================================================
# 1. 数据
# ============================================================
exchange = ccxt.okx({'enableRateLimit': True})

def fetch_ohlcv(symbol, tf, since):
    data, cur = [], since
    while True:
        b = exchange.fetch_ohlcv(symbol, tf, since=cur, limit=1000)
        if not b: break
        data.extend(b); cur = b[-1][0] + 1
    df = pd.DataFrame(data, columns=['ts','o','h','l','c','v'])
    df['ts'] = pd.to_datetime(df['ts'], unit='ms')
    return df.drop_duplicates('ts').sort_values('ts').reset_index(drop=True)

now = datetime.now(timezone.utc)
s1d = int((now - timedelta(days=200)).timestamp() * 1000)
print("拉取数据...")
df = fetch_ohlcv('ETH/USDT', '1d', s1d)
df4h = fetch_ohlcv('ETH/USDT', '4h', s1d)
df1w = fetch_ohlcv('ETH/USDT', '1w', int((now - timedelta(days=400)).timestamp() * 1000))
print(f"1d:{len(df)} 4h:{len(df4h)} 1w:{len(df1w)}")

# ============================================================
# 2. 指标
# ============================================================
df['ma30'] = df['c'].rolling(30).mean()
df['dev'] = (df['c'] - df['ma30']) / df['ma30'] * 100

def atr(df, n=14):
    tr = pd.concat([
        df['h'] - df['l'],
        (df['h'] - df['c'].shift(1)).abs(),
        (df['l'] - df['c'].shift(1)).abs()
    ], axis=1).max(axis=1)
    return tr.rolling(n).mean()

df['atr'] = atr(df)

def trend(d, idx, w=20):
    if idx < w: return '横盘'
    r = d.iloc[idx-w:idx]; m = w//2
    if r['h'].iloc[m:].max() > r['h'].iloc[:m].max() and r['l'].iloc[m:].min() > r['l'].iloc[:m].min():
        return '上升'
    if r['h'].iloc[m:].max() < r['h'].iloc[:m].max() and r['l'].iloc[m:].min() < r['l'].iloc[:m].min():
        return '下降'
    return '横盘'

def score(dev, t4h, wt):
    if dev < -15: b = 10
    elif dev < -10: b = 9
    elif dev < -5: b = 7
    elif dev < 5: b = 5
    elif dev < 10: b = 3
    else: b = 1
    a = 0
    if t4h == '上升': a += 1
    elif t4h == '下降': a -= 1
    if wt == '上升': a += 1
    elif wt == '下降': a -= 1
    return max(1, min(10, b + a)), max(1, min(10, (11 - b) - a))

# ============================================================
# 3. 回测
# ============================================================
CAP = 10000.0
FEE = 0.0004
EQUITY_PCT = 0.05  # 投入5%权益
LEV = 5  # 杠杆
START = 90

cap = CAP
pos = 0; ep = 0; ei = 0; max_d = 0; trades = []; cd = 0
equity = [CAP]

for i in range(START, len(df)):
    r = df.iloc[i]; c = r['c']; dev = r['dev']; atr_v = r['atr']
    if np.isnan(dev) or np.isnan(atr_v): equity.append(cap); continue
    if cd > 0: cd -= 1; equity.append(cap); continue

    # 对应趋势
    m4h = df4h['ts'] <= r['ts']
    t4h = trend(df4h, m4h.sum()-1) if m4h.any() else '横盘'
    mw = df1w['ts'] <= r['ts']
    wt = trend(df1w, mw.sum()-1, 8) if mw.any() else '横盘'
    ls, ss = score(dev, t4h, wt)

    # 名义仓位 = 5% × 5x = 25%资金
    notional_pct = EQUITY_PCT * LEV  # 0.25

    # ========== 持仓管理 ==========
    if pos == 1:
        max_d = max(max_d, dev)
        pnl_pct = (c / ep - 1)
        # 安全网：亏损超过 ATR×3 时止损（Paul Wei 不用，但回测防极端）
        atr_stop = atr_v * 3 / ep * 100
        unreal = pnl_pct * 100

        do_exit = False; reason = ''
        if unreal < -atr_stop:
            do_exit = True; reason = f'ATR止损(亏{abs(unreal):.1f}%>{atr_stop:.1f}%)'
        elif dev > 10:
            do_exit = True; reason = '过热区(>+10%)'
        elif t4h == '下降' and dev > 5:
            do_exit = True; reason = '4h转空+偏高'
        elif i >= 3:
            red = sum(1 for j in range(3) if df['c'].iloc[i-j] < df['o'].iloc[i-j])
            if red >= 3 and dev > 2:
                do_exit = True; reason = '连续3阴+动能减弱'
        # 反向信号（即使亏损也平仓，如果反向score>=9）
        if ss >= 9 and not do_exit:
            do_exit = True; reason = f'强反向信号(SS={ss})'

        if do_exit:
            pnl = pnl_pct - FEE
            cap *= (1 + pnl * notional_pct)
            trades.append({
                'in': df['ts'].iloc[ei].strftime('%m-%d'), 'out': r['ts'].strftime('%m-%d'),
                'dir': 'LONG', 'ep': round(ep,2), 'xp': round(c,2),
                'pnl': round(pnl*100,2), 'reason': reason,
                'days': i-ei, 'max_dev': round(max_d,1)
            })
            pos = 0; cd = 2
            # 强反向：直接反手
            if '反向' in reason and ss >= 9:
                pos = -1; ep = c; ei = i; max_d = dev; cap *= (1 - FEE)

    elif pos == -1:
        max_d = min(max_d, dev)
        pnl_pct = (ep / c - 1)
        atr_stop = atr_v * 3 / ep * 100
        unreal = pnl_pct * 100

        do_exit = False; reason = ''
        if unreal < -atr_stop:
            do_exit = True; reason = f'ATR止损(亏{abs(unreal):.1f}%>{atr_stop:.1f}%)'
        elif dev < -15:
            do_exit = True; reason = '超跌区(<-15%)'
        elif t4h == '上升' and dev < -5:
            do_exit = True; reason = '4h转多+偏低'
        elif i >= 3:
            green = sum(1 for j in range(3) if df['c'].iloc[i-j] > df['o'].iloc[i-j])
            if green >= 3 and dev < -2:
                do_exit = True; reason = '连续3阳+动能减弱'
        if ls >= 9 and not do_exit:
            do_exit = True; reason = f'强反向信号(LS={ls})'

        if do_exit:
            pnl = pnl_pct - FEE
            cap *= (1 + pnl * notional_pct)
            trades.append({
                'in': df['ts'].iloc[ei].strftime('%m-%d'), 'out': r['ts'].strftime('%m-%d'),
                'dir': 'SHORT', 'ep': round(ep,2), 'xp': round(c,2),
                'pnl': round(pnl*100,2), 'reason': reason,
                'days': i-ei, 'max_dev': round(max_d,1)
            })
            pos = 0; cd = 2
            if '反向' in reason and ls >= 9:
                pos = 1; ep = c; ei = i; max_d = dev; cap *= (1 - FEE)

    # ========== 开仓 ==========
    if pos == 0 and cd == 0:
        if ls >= 7:
            pos = 1; ep = c; ei = i; max_d = dev; cap *= (1 - FEE)
        elif ss >= 7:
            pos = -1; ep = c; ei = i; max_d = dev; cap *= (1 - FEE)

    equity.append(cap)

# 收盘平仓
if pos != 0:
    c = df['c'].iloc[-1]
    pnl = (c/ep - 1) if pos == 1 else (ep/c - 1)
    pnl -= FEE
    cap *= (1 + pnl * notional_pct)
    trades.append({
        'in': df['ts'].iloc[ei].strftime('%m-%d'), 'out': df['ts'].iloc[-1].strftime('%m-%d'),
        'dir': 'LONG' if pos == 1 else 'SHORT', 'ep': round(ep,2), 'xp': round(c,2),
        'pnl': round(pnl*100,2), 'reason': '到期',
        'days': len(df)-1-ei, 'max_dev': round(max_d,1)
    })

# ============================================================
# 4. 统计
# ============================================================
T = pd.DataFrame(trades); n = len(T)
if n == 0: print("无交易"); exit()

w = T[T['pnl']>0]; l = T[T['pnl']<=0]
wr = len(w)/n*100; aw = w['pnl'].mean() if len(w) else 0; al = l['pnl'].mean() if len(l) else 0
pf = abs(w['pnl'].sum()/l['pnl'].sum()) if len(l) and l['pnl'].sum() else float('inf')
ret = (cap/CAP-1)*100
eq = np.array(equity); pk = np.maximum.accumulate(eq); dd = ((pk-eq)/pk).max()*100
days = (df['ts'].iloc[-1] - df['ts'].iloc[START]).days
ann = ((cap/CAP)**(365/max(days,1))-1)*100 if days > 0 else 0

lt = T[T['dir']=='LONG']; st = T[T['dir']=='SHORT']

# 手续费
total_fee = n * 2 * FEE * CAP

print("\n" + "="*65)
print("  Paul Wei 框架 v3 — ETH/USDT 日线")
print("="*65)
print(f"  {df['ts'].iloc[START].strftime('%Y-%m-%d')} ~ {df['ts'].iloc[-1].strftime('%Y-%m-%d')} ({days}天)")
print(f"  ${CAP:,.0f} → ${cap:,.2f}  ({ret:+.2f}%)  年化 {ann:+.1f}%")
print(f"  最大回撤: {dd:.1f}%  |  手续费: ${total_fee:,.0f}")
print("-"*65)
print(f"  {n}笔  胜率{wr:.0f}%  盈亏比{pf:.2f}  平均持仓{T['days'].mean():.0f}天")
print(f"  盈利: +{aw:.2f}%  亏损: {al:.2f}%")
if len(lt): print(f"  做多 {len(lt)}笔 ({(lt['pnl']>0).sum()}胜)")
if len(st): print(f"  做空 {len(st)}笔 ({(st['pnl']>0).sum()}胜)")
print("-"*65)

print("\n  逐笔:")
for _, t in T.iterrows():
    s = "+" if t['pnl']>0 else ""
    print(f"  {t['in']}→{t['out']} {t['dir']:5s} {t['ep']}→{t['xp']}  {s}{t['pnl']:.2f}%  {t['reason']}  ({t['days']}d dev→{t['max_dev']}%)")

print("\n" + "="*65)
print("  vs Stoch 策略 (同期间 OKX ETH/USDT)")
print(f"  Paul Wei v3:  {ret:+.2f}%  回撤{dd:.1f}%  {n}笔  胜率{wr:.0f}%  pf={pf:.2f}")
print(f"  Stoch:        -21.61%  回撤52.5%  274笔  胜率27%  pf=0.98")
print("="*65)

# 资金曲线统计
eq_arr = np.array(equity)
months = days / 30
print(f"\n  资金曲线:")
print(f"  初始 ${CAP:,.0f}")
for m in range(1, int(months)+2):
    idx = min(m * 30 + START, len(eq_arr)-1)
    if idx >= len(eq_arr): break
    chg = (eq_arr[idx]/CAP-1)*100
    bar = "+" * max(0, int(chg/2)) if chg > 0 else "-" * max(0, int(-chg/2))
    print(f"  +{m:2d}月  ${eq_arr[idx]:,.0f}  ({chg:+.1f}%)  {bar}")
