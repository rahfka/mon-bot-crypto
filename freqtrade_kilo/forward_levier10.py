"""Paper forward levier 10 BTC, moins mauvaise combinaison grille 29/12/2026.
15m cassure 20 bougies dans tendance 1h, long/short, marge 8.50 x4 max,
levier 10 (notionnel 85), stop net -0.45 frais inclus, lock +0.35,
trailing repli 0.05 sur close prix reel, frais 0.045%/cote.
Journal separe state/forward-levier10.json. Aucun ordre reel, aucune cle.
Criteres arret pre-enregistres: voir CRITERES-LEVIER10.md.
"""
from __future__ import annotations
import json, os
from pathlib import Path
import numpy as np, pandas as pd
ROOT=Path(__file__).resolve().parent
DATA=ROOT/"user_data"/"data"/"hyperliquid"/"futures"
STATE=Path(os.environ.get("FORWARD_LEV10_STATE",ROOT/"state"/"forward-levier10.json"))
FEE=0.00045; MARGIN=8.50; LEV=10; NOTIONAL=MARGIN*LEV
STOP=0.45; LOCK=0.35; TRAIL=0.05; MAX_POS=4; CAPITAL=34.0
def ema(s,n): return s.ewm(span=n,adjust=False,min_periods=n).mean()
def load(tf):
    df=pd.read_feather(DATA/f"BTC_USDC_USDC-{tf}-futures.feather")
    df["date"]=pd.to_datetime(df["date"],utc=True)
    return df.sort_values("date").reset_index(drop=True)
def net_pnl(trade,price):
    sign=1 if trade["side"]=="long" else -1
    return NOTIONAL*(sign*(price/trade["entry"]-1)-2*FEE)
def main():
    m15,h1=load("15m"),load("1h")
    m15["ema20"]=ema(m15["close"],20)
    h1["ema20"],h1["ema50"]=ema(h1["close"],20),ema(h1["close"],50)
    m15=m15.iloc[:-1]; last=m15.iloc[-1]
    if STATE.exists(): state=json.loads(STATE.read_text())
    else:
        state={"wallet":CAPITAL,"open":[],"closed":[],"last_processed":last["date"].isoformat(),"started":last["date"].isoformat(),"params":{"stop":STOP,"lock":LOCK,"trail":TRAIL,"margin":MARGIN,"lev":LEV,"max_pos":MAX_POS}}
        STATE.parent.mkdir(parents=True,exist_ok=True); STATE.write_text(json.dumps(state,indent=1))
        print(json.dumps({"forward_lev10_init":True,"closed":0,"wallet":CAPITAL,"started":state["started"]})); return
    new=m15[m15["date"]>pd.Timestamp(state["last_processed"])]
    for _,row in new.iterrows():
        idx=row.name
        # sorties d'abord, stop avant favorable
        still=[]
        for t in state["open"]:
            sign=1 if t["side"]=="long" else -1
            adverse=row["low"] if sign>0 else row["high"]
            if net_pnl(t,adverse)<=-STOP:
                # prix stop net exact
                sp=t["entry"]*(1+sign*(-STOP/NOTIONAL+2*FEE))
                pnl=net_pnl(t,sp); state["wallet"]+=pnl
                state["closed"].append({**t,"exit":sp,"exit_time":row["date"].isoformat(),"reason":"stop","pnl_usdc":round(pnl,4)}); continue
            pnl_close=net_pnl(t,row["close"])
            t["peak"]=max(t.get("peak",pnl_close),pnl_close)
            if t["peak"]>=LOCK and pnl_close<=t["peak"]-TRAIL:
                state["wallet"]+=pnl_close
                state["closed"].append({**t,"exit":float(row["close"]),"exit_time":row["date"].isoformat(),"reason":"trailing","pnl_usdc":round(pnl_close,4)}); continue
            still.append(t)
        state["open"]=still
        # entree cassure 20 bougies tendance 1h
        if len(state["open"])<MAX_POS and idx>=20:
            window=m15.iloc[idx-20:idx]
            h1r=h1[h1["date"]<=row["date"]].iloc[-1]
            side=None
            if row["close"]>window["high"].max() and h1r["ema20"]>h1r["ema50"]: side="long"
            if row["close"]<window["low"].min() and h1r["ema20"]<h1r["ema50"]: side="short"
            if side and not any(t["side"]==side for t in state["open"]):
                state["open"].append({"side":side,"entry":float(row["close"]),"entry_time":row["date"].isoformat(),"peak":net_pnl({"side":side,"entry":float(row["close"])},float(row["close"]))})
        state["last_processed"]=row["date"].isoformat()
    STATE.write_text(json.dumps(state,indent=1))
    closed=state["closed"]; wins=sum(1 for t in closed if t["pnl_usdc"]>0)
    print(json.dumps({"wallet":round(state["wallet"],4),"closed":len(closed),"open":len(state["open"]),"winrate":round(wins/len(closed),3) if closed else None,"net":round(state["wallet"]-CAPITAL,4)}))
if __name__=="__main__": main()
