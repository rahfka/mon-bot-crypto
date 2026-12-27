#!/usr/bin/env python3
"""Conservative local approximation while Freqtrade market loading is 429.

This is not a substitute for the Freqtrade backtest on GitHub Actions. It uses
the same entry logic and R exits on downloaded Hyperliquid candles, next-candle
entry, 0.045% fee per side on notional, and adverse intrabar ordering.
"""
from pathlib import Path
import json
import pandas as pd

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "user_data" / "data" / "hyperliquid"

def ema(s, n): return s.ewm(span=n, adjust=False, min_periods=n).mean()
def rsi(close):
    d = close.diff(); g = d.clip(lower=0).ewm(alpha=1/14, adjust=False).mean(); l = (-d.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    return 100 - 100 / (1 + g / l.replace(0, pd.NA))

def load(tf):
    df = pd.read_feather(DATA / f"BTC_USDC_USDC-{tf}-futures.feather")
    df["ema20"], df["ema50"], df["rsi"] = ema(df.close,20), ema(df.close,50), rsi(df.close)
    return df

base, h1, h4 = load("15m"), load("1h"), load("4h")
base["atr_pct"] = (base.high-base.low).rolling(14).mean()/base.close
base["volume_ma"] = base.volume.rolling(20).mean()
for df, suffix in [(h1,"1h"),(h4,"4h")]:
    part = df[["date","close","ema20","ema50"]].rename(columns={"close":f"close_{suffix}","ema20":f"ema20_{suffix}","ema50":f"ema50_{suffix}"})
    base = pd.merge_asof(base.sort_values("date"), part.sort_values("date"), on="date", direction="backward")

long_trend=(base.ema20_4h>base.ema50_4h)&(base.close_1h>base.ema20_1h)&(base.ema20_1h>base.ema50_1h)
short_trend=(base.ema20_4h<base.ema50_4h)&(base.close_1h<base.ema20_1h)&(base.ema20_1h<base.ema50_1h)
long_trigger=(base.close.shift(1)<=base.ema20.shift(1))&(base.close>base.ema20)&(base.close>base.open)
short_trigger=(base.close.shift(1)>=base.ema20.shift(1))&(base.close<base.ema20)&(base.close<base.open)
ok=base.atr_pct.between(.0005,.01)&(base.volume>.7*base.volume_ma)
base["signal"]=0
base.loc[long_trend&long_trigger&ok&base.rsi.between(45,68),"signal"]=1
base.loc[short_trend&short_trigger&ok&base.rsi.between(32,55),"signal"]=-1
base=base[base.date>="2026-11-20"].reset_index(drop=True)

wallet=1000.0; peak=wallet; max_dd=0; trades=[]; i=0; cooldown_until=-1; stoploss_times=[]
while i < len(base)-1:
    side=int(base.loc[i,"signal"])
    # 3 stoplosses in 24h -> pause 24h (96 x 15m)
    recent=[t for t in stoploss_times if i-t<96]
    if side==0 or i<=cooldown_until or len(recent)>=3:
        i+=1; continue
    entry_i=i+1; entry=float(base.loc[entry_i,"open"]); risk_dist=entry*.012
    stop=entry-risk_dist if side>0 else entry+risk_dist
    target=entry+2.5*risk_dist if side>0 else entry-2.5*risk_dist
    best=entry; exit_price=None; reason=None; j=entry_i
    while j < len(base):
        high,low=float(base.loc[j,"high"]),float(base.loc[j,"low"])
        # Adverse first: stop before target/trailing update.
        if (side>0 and low<=stop) or (side<0 and high>=stop):
            exit_price,reason=stop,"stop"; break
        if (side>0 and high>=target) or (side<0 and low<=target):
            exit_price,reason=target,"target_2_5R"; break
        best=max(best,high) if side>0 else min(best,low)
        profit_r=((best-entry)/risk_dist if side>0 else (entry-best)/risk_dist)
        if profit_r>=.75:
            new_stop=best-.35*risk_dist if side>0 else best+.35*risk_dist
            stop=max(stop,new_stop) if side>0 else min(stop,new_stop)
        elif profit_r>=.5:
            new_stop=entry+.05*risk_dist if side>0 else entry-.05*risk_dist
            stop=max(stop,new_stop) if side>0 else min(stop,new_stop)
        j+=1
    if exit_price is None:
        j=len(base)-1; exit_price=float(base.loc[j,"close"]); reason="end_of_data"
    gross_r=((exit_price-entry)/risk_dist if side>0 else (entry-exit_price)/risk_dist)
    # Fee in R: notional/entry risk. Risk budget = .5% wallet; notional = risk_budget/.012.
    fee_r=(.00045*2)/.012
    net_r=gross_r-fee_r
    pnl=wallet*.005*net_r
    wallet+=pnl; peak=max(peak,wallet); max_dd=max(max_dd,(peak-wallet)/peak)
    trades.append({"entry_time":str(base.loc[entry_i,"date"]),"exit_time":str(base.loc[j,"date"]),"side":"long" if side>0 else "short","entry":entry,"exit":exit_price,"reason":reason,"net_r":round(net_r,3),"pnl":round(pnl,2),"wallet":round(wallet,2)})
    if reason=="stop": stoploss_times.append(j)
    cooldown_until=j+4; i=j+1

result={"period":[str(base.date.iloc[0]),str(base.date.iloc[-1])],"trades":len(trades),"wins":sum(t["net_r"]>0 for t in trades),"net_r":round(sum(t["net_r"] for t in trades),3),"wallet_start":1000,"wallet_end":round(wallet,2),"return_pct":round((wallet/1000-1)*100,3),"max_drawdown_pct":round(max_dd*100,3),"fee_r_per_trade":round((.00045*2)/.012,3),"trades_detail":trades}
out=ROOT/"state"/"local-backtest.json"; out.parent.mkdir(exist_ok=True); out.write_text(json.dumps(result,indent=2))
print(json.dumps({k:v for k,v in result.items() if k!="trades_detail"},indent=2))
for t in trades: print(t)
