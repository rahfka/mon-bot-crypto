        if pos:
            entry = float(pos["entry_price"])
            side = pos["side"]
            contracts = float(pos.get("contracts") or 0.0)
            pnl_pct = float(pos["pnl_pct"])
            real_pnl_usdc = float(pos["pnl_usdc"])
            notional_pos = float(pos.get("notional") or (contracts * entry))
            est_fees_usdc = max(0.05, notional_pos * roundtrip_cost_pct(cfg))
            projected_net_pnl_usdc = real_pnl_usdc - est_fees_usdc
            min_net_exit_req = max(0.01, MIN_NET_PROFIT_EXIT_USDC)

            atr_sl_px = entry * (1.0 - sl_dist_ratio) if side == "long" else entry * (1.0 + sl_dist_ratio)
            if MAX_LOSS_PER_TRADE_USDC > 0:
                usdc_sl_px = compute_usdc_sl_price(side, entry, contracts, MAX_LOSS_PER_TRADE_USDC)
                default_init_sl = max(usdc_sl_px, atr_sl_px) if side == "long" else min(usdc_sl_px, atr_sl_px)
            else:
                default_init_sl = atr_sl_px

            now_sec = time.time()
            with state_lock:
                meta = active_position_meta.setdefault(symbol, {
                    "side": side,
                    "entry_price": entry,
                    "entry_bar_ts": signal_bar_ts,
                    "entry_time_sec": now_sec,
                    "peak_price": entry,
                    "trough_price": entry,
                    "peak_pnl_usdc": max(0.0, real_pnl_usdc),
                    "trailing_active": False,
                    "initial_sl_price": default_init_sl,
                    "last_synced_sl": None,
                })
                entry_bar_ts = meta.get("entry_bar_ts", signal_bar_ts)
                entry_time_sec = float(meta.get("entry_time_sec") or now_sec)
                init_sl = float(meta.get("initial_sl_price") or default_init_sl)
                last_synced_sl = meta.get("last_synced_sl")
                peak_pnl_prev = float(meta.get("peak_pnl_usdc") or 0.0)
                trailing_active = bool(meta.get("trailing_active", False))

            tf_sec = max(tf_to_seconds(cfg.base_tf), 60)
            bars_elapsed = elapsed_bars_between(entry_bar_ts, current_bar_ts, tf_sec)
            sec_elapsed = max(0.0, now_sec - entry_time_sec)
            req_min_bars = max(int(cfg.min_hold_bars or 0), int(DEFAULT_MIN_HOLD_BARS or 0))
            min_hold_ok = (bars_elapsed >= req_min_bars) and (sec_elapsed >= MIN_HOLD_SECONDS)
            tp_min_time_ok = (bars_elapsed >= req_min_bars) and (sec_elapsed >= MIN_HOLD_SECONDS)

            analysis["status"] = f"Position {side.upper()} ({bars_elapsed}/{cfg.max_hold_bars}b)"
            analysis["setup"] = f"Entrée {entry}$ | Brut {real_pnl_usdc:+.4f}$ | Net≈{projected_net_pnl_usdc:+.4f}$"

            if MAX_LOSS_PER_TRADE_USDC > 0 and real_pnl_usdc <= -abs(MAX_LOSS_PER_TRADE_USDC):
                line = close_position(
                    symbol, pos, f"Stop Loss -{abs(MAX_LOSS_PER_TRADE_USDC):.2f} USDC",
                    live_price, pnl_pct, real_pnl_usdc, signal_bar_ts, balance_hint=free_usdc,
                )
                analysis["status"] = f"Clôturée (SL -{abs(MAX_LOSS_PER_TRADE_USDC):.2f}$)"
                analysis["detail"] = line
                return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

            activate_pnl_target = max(
                est_fees_usdc + max(0.0, TRAILING_EXTRA_OVER_FEES_USDC),
                TRAILING_ACTIVATE_USDC if TRAILING_ACTIVATE_USDC > 0 else (est_fees_usdc + 0.05),
            )
            callback_usdc = max(0.02, TRAILING_CALLBACK_USDC)
            trail_dist_px = max(float(cfg.trailing_dist_mult or DEFAULT_TRAILING_DIST_MULT), 0.1) * atr

            with state_lock:
                new_peak_pnl = max(peak_pnl_prev, real_pnl_usdc)
                meta["peak_pnl_usdc"] = new_peak_pnl
                if side == "long":
                    peak_px = max(float(meta.get("peak_price", entry)), live_price)
                    meta["peak_price"] = peak_px
                else:
                    trough_px = min(float(meta.get("trough_price", entry)), live_price)
                    meta["trough_price"] = trough_px

                if not trailing_active and new_peak_pnl >= activate_pnl_target and projected_net_pnl_usdc >= min_net_exit_req:
                    trailing_active = True
                    meta["trailing_active"] = True

            sl_price = init_sl
            tp_price = entry * (1.0 + tp_dist_ratio) if side == "long" else entry * (1.0 - tp_dist_ratio)
            sl_label = "SL ATR"

            if trailing_active:
                locked_net_target = max(min_net_exit_req, new_peak_pnl - est_fees_usdc - callback_usdc)
                usdc_trail_px = compute_usdc_trailing_sl_price(side, entry, contracts, locked_net_target + est_fees_usdc)

                if side == "long":
                    atr_trail_px = peak_px - trail_dist_px
                    new_trail = max(atr_trail_px, usdc_trail_px)
                    reversal_hit = (live_price <= new_trail) or ((new_peak_pnl - real_pnl_usdc) >= callback_usdc)
                    if new_trail > sl_price:
                        sl_price = new_trail
                        sl_label = f"Trail Net ({sl_price:.2f}$)"
                        synced = sync_trailing_sl_on_exchange(
                            symbol, side, float(pos["contracts"]), sl_price, tp_price, spot_mode, prev_synced_sl=last_synced_sl
                        )
                        if synced:
                            with state_lock:
                                meta["last_synced_sl"] = sl_price
                            save_daily_state()
                else:
                    atr_trail_px = trough_px + trail_dist_px
                    new_trail = min(atr_trail_px, usdc_trail_px)
                    reversal_hit = (live_price >= new_trail) or ((new_peak_pnl - real_pnl_usdc) >= callback_usdc)
                    if new_trail < sl_price:
                        sl_price = new_trail
                        sl_label = f"Trail Net ({sl_price:.2f}$)"
                        synced = sync_trailing_sl_on_exchange(
                            symbol, side, float(pos["contracts"]), sl_price, tp_price, spot_mode, prev_synced_sl=last_synced_sl
                        )
                        if synced:
                            with state_lock:
                                meta["last_synced_sl"] = sl_price
                            save_daily_state()

                if reversal_hit and projected_net_pnl_usdc >= min_net_exit_req:
                    line = close_position(
                        symbol,
                        pos,
                        f"Trailing Profit Net ({projected_net_pnl_usdc:+.4f}$)",
                        live_price,
                        pnl_pct,
                        real_pnl_usdc,
                        signal_bar_ts,
                        balance_hint=free_usdc,
                    )
                    analysis["status"] = "Clôturée (Profit Net)"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

            tp_hit = (live_price >= tp_price) if side == "long" else (live_price <= tp_price)
            if tp_hit and tp_min_time_ok and projected_net_pnl_usdc > 0:
                line = close_position(symbol, pos, "Take-Profit Rapide", live_price, pnl_pct, real_pnl_usdc, signal_bar_ts, balance_hint=free_usdc)
                analysis["status"] = "Clôturée (TP)"
                analysis["detail"] = line
                return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

            sl_hit = (live_price <= sl_price) if side == "long" else (live_price >= sl_price)
            if min_hold_ok and sl_hit:
                line = close_position(symbol, pos, sl_label, live_price, pnl_pct, real_pnl_usdc, signal_bar_ts, balance_hint=free_usdc)
                analysis["status"] = f"Clôturée ({sl_label})"
                analysis["detail"] = line
                return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

            trend_broken = ((ema9 < ema21) or (not htf_bull)) if side == "long" else ((ema9 > ema21) or (not htf_bear))
            if cfg.early_exit_on_trend_break and min_hold_ok and trend_broken and projected_net_pnl_usdc >= min_net_exit_req:
                line = close_position(symbol, pos, "Sortie Tendance/HTF", live_price, pnl_pct, real_pnl_usdc, signal_bar_ts, balance_hint=free_usdc)
                analysis["status"] = "Clôturée (Tendance)"
                analysis["detail"] = line
                return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

            if bars_elapsed >= cfg.max_hold_bars:
                line = close_position(symbol, pos, f"Temps max ({cfg.max_hold_bars}b)", live_price, pnl_pct, real_pnl_usdc, signal_bar_ts, balance_hint=free_usdc)
                analysis["status"] = "Clôturée (Temps max)"
                analysis["detail"] = line
                return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

            icon_side = "🟢 LONG" if side == "long" else "🔻 SHORT"
            line = (
                f"{icon_side} {symbol} [{cfg.base_tf}/{cfg.htf_tf}] | Taille: {pos['contracts']} | Entrée: {entry}$ | "
                f"Actuel: {live_price}$ | Brut: {real_pnl_usdc:+.4f}$ | Net≈{projected_net_pnl_usdc:+.4f}$ | {sl_label}"
            )
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis
