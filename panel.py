#!/usr/bin/env python3
"""三方紙上帳戶；只使用當時可得行情，Claude 完全沿用既有結果。"""
import copy
import json
import math
from datetime import datetime
import sim

OVERNIGHT_BLOCK = -1.5
GPT_RETEST = 0.998
GPT_CEILING = 1.008
GPT_BREAK = 0.997
GPT_BOUNCE = 1.004
GPT_BATCH = 400
GPT_PROFIT = 1.03
GPT_STOP = 0.98
SMA_FAST, SMA_SLOW = 5, 20
RSI_PERIOD = 14
RSI_MIN, RSI_MAX = 50, 70
MACD_FAST, MACD_SLOW, MACD_SIGNAL = 12, 26, 9
MANUS_FIRST = 0.5
MANUS_STOP = 0.97
MANUS_PROFIT = 1.04
COLORS = {'GPT': '#34765f', 'Manus': '#8062a0', 'Claude': '#947945'}


def momentum(rows):
    """Wilder RSI 以首 14 次漲跌平均暖機；MACD 以首價初始化 EMA。"""
    output, changes = [], []
    gain = loss = fast = slow = signal = None
    for i, row in enumerate(rows):
        value = row['close'] + row['cumulative_dividend']
        if i:
            changes.append(value - (rows[i-1]['close'] + rows[i-1]['cumulative_dividend']))
        rsi = None
        if len(changes) == RSI_PERIOD:
            gain = sum(max(x, 0) for x in changes) / RSI_PERIOD
            loss = sum(max(-x, 0) for x in changes) / RSI_PERIOD
        elif len(changes) > RSI_PERIOD:
            gain = (gain * (RSI_PERIOD-1) + max(changes[-1], 0)) / RSI_PERIOD
            loss = (loss * (RSI_PERIOD-1) + max(-changes[-1], 0)) / RSI_PERIOD
        if gain is not None:
            rsi = 50.0 if gain == loss == 0 else 100.0 if loss == 0 else 100 - 100 / (1 + gain/loss)
        fast = value if fast is None else fast + 2/(MACD_FAST+1)*(value-fast)
        slow = value if slow is None else slow + 2/(MACD_SLOW+1)*(value-slow)
        macd = fast-slow
        signal = macd if signal is None else signal + 2/(MACD_SIGNAL+1)*(macd-signal)
        output.append(dict(row, rsi=rsi, macd=macd, macd_signal=signal))
    return output


def gpt_levels(day, previous):
    low = min(day['low'], previous['low'])
    return dict(l2=low, retest=sim.tick(day['close']*GPT_RETEST), ceiling=sim.tick(low*GPT_CEILING))


def gpt_checks(bar, levels):
    return [bar['low'] <= levels['retest'] and bar['low'] >= levels['l2']*GPT_BREAK,
            bar['close'] >= bar['low']*GPT_BOUNCE, bar['close'] <= levels['ceiling']]


def manus_entry(day):
    return (all(day.get(k) is not None for k in ('ma5', 'ma20', 'rsi', 'macd', 'macd_signal'))
            and day['close'] > day['ma5'] > day['ma20'] and day['close'] > day['ma20']
            and RSI_MIN <= day['rsi'] <= RSI_MAX and day['macd'] > day['macd_signal'])


def economic(day, position):
    return day['close'] + position['dividends']/position['shares']


def exit_reason(name, day, position):
    if not position:
        return None
    if name == 'GPT':
        if day['close'] < position['l2']*GPT_STOP:
            return f"補充規則：收盤 {day['close']:.2f} < 最近進場 L2 的 98%（{position['l2']*GPT_STOP:.2f}），停損"
        if economic(day, position) >= position['price']*GPT_PROFIT:
            return f"補充規則：含息價 {economic(day, position):.2f} ≥ 均價的 103%（{position['price']*GPT_PROFIT:.2f}），停利"
    else:
        if day['ma20'] is not None and day['close'] < day['ma20']*MANUS_STOP:
            return f"收盤 {day['close']:.2f} < SMA20 的 97%（{day['ma20']*MANUS_STOP:.2f}），趨勢失效"
        if economic(day, position) >= position['price']*MANUS_PROFIT:
            return f"含息價 {economic(day, position):.2f} ≥ 成本的 104%（{position['price']*MANUS_PROFIT:.2f}），保護獲利"
    return None


def statement(stage, day, conclusion, reasons, levels):
    return dict(stage=stage, date=day, conclusion=conclusion, reasons=reasons[:4], watch=levels)


def close_view(name, day, levels, position, pending):
    reason = exit_reason(name, day, position)
    if name == 'GPT':
        watch = [{'label': '近兩日低點 L2', 'price': levels['l2']}, {'label': '回測線', 'price': levels['retest']}, {'label': '最高限價', 'price': levels['ceiling']}]
        reasons = [f"龍哥，我會盯 {levels['retest']:.2f}～{levels['ceiling']:.2f} 元，不事先掛單；{levels['ceiling']:.2f} 是最高限價。",
                   f"低點須 ≥ {levels['l2']*GPT_BREAK:.2f}，從低點反彈至少 {(GPT_BOUNCE-1)*100:.1f}%；每次最多 {GPT_BATCH} 股。"]
        conclusion = '賣' if reason or pending else '觀望'
    else:
        f = lambda x: '資料不足' if x is None else f'{x:.2f}'
        watch = [{'label': 'SMA20 站回', 'price': day['ma20']}, {'label': '當日低點', 'price': day['low']}, {'label': '防守線', 'price': day['ma20']*MANUS_STOP if day['ma20'] else None}]
        reasons = [f"SMA5 {f(day['ma5'])}／SMA20 {f(day['ma20'])}；收盤 {day['close']:.2f}。",
                   f"RSI14 {f(day['rsi'])}（需 {RSI_MIN}～{RSI_MAX}）；MACD {f(day['macd'])}／訊號線 {f(day['macd_signal'])}。",
                   '分兩段進場；第二段須完整條件仍成立且不低於成本。RSI 偏弱不單獨賣出。']
        conclusion = '賣' if reason or pending == '賣' else ('加碼' if position else '買') if manus_entry(day) and (not position or position['batches'] < 2 and day['close'] >= position['price']) else '觀望'
    if reason:
        reasons.append(reason + '；次日有 K 棒才於 09:30 成交。')
    else:
        reasons.append('出場與延後進場委託保留到有效 09:30 K；未成交不計入筆數。' if pending else '需等隔夜資料與有效 09:00～09:30 K，才能決定。')
    return statement('close', day['date'], conclusion, reasons, watch)


def affordable(cash, price, cap=None):
    shares = math.floor(cash/(price*(1+sim.FEE_RATE)))
    if cap is not None:
        shares = min(shares, cap)
    while shares and sim.money(price*shares+sim.fee(price*shares)) > cash:
        shares -= 1
    return shares


def replay(name, days, intraday, overnight, now, timeline):
    cash, position, pending = sim.INITIAL_CASH, None, None
    records, sessions, equity, closed, views = [], [], [], [], {}
    # 呼叫端會傳入當次的股息事件，避免測試或更新時混用舊快取。
    events = timeline['events']
    bars = {r['date']: r for r in intraday.values() if r['time'] == '09:00' and datetime.fromisoformat(r['available_at']) <= now}
    by_date = {r['date']: r for r in days}
    dates = set(by_date) | set(bars)
    if now.weekday() < 5 and (now.hour, now.minute) >= (9, 30):
        dates.add(now.date().isoformat())
    previous = before = None
    dividend_total = realized = 0.0
    for target in sorted(dates):
        day = by_date.get(target)
        if target >= sim.START and previous:
            levels = gpt_levels(previous, before or previous)
            view = views[previous['date']]
            pre = sim.premarket(overnight, target, dict(buy_zone=[0, 0], sell_zone=[0, 0]))
            pre_reasons = [f"隔夜分數 {pre['score']:+.2f}%；≤ {OVERNIGHT_BLOCK}% 時延後買進。" if pre['ready'] else pre['reason'],
                           'GPT 以隔夜分數代替原話的盤前試撮價；缺資料不建立買單。' if name == 'GPT' else '進場延後不取消；出場仍依昨收訊號等有效 09:30 K。']
            pre_view = statement('premarket', target, '資料不足' if not pre['ready'] else '觀望', pre_reasons, view['watch'])
            if position and events.get(target):
                amount = sim.money(events[target]*position['shares'])
                cash = sim.money(cash+amount)
                position['dividends'] = sim.money(position['dividends']+amount)
                dividend_total = sim.money(dividend_total+amount)
                records.append(dict(date=target, action='配息', price=events[target], shares=position['shares'], amount=amount, pnl=amount, reason='昨收持股資格，除息日入現金'))
            bar = bars.get(target)
            action, reason = '觀望', '條件未通過，維持現金或原持倉'
            if not bar:
                action, reason = '資料不足', '缺 09:00～09:30 的 30 分 K，不動作；保留待成交訊號'
            elif pending == '賣' and position:
                action, reason = '賣', '執行先前收盤出場訊號，09:30 全數賣出'
            elif not pre['ready'] or pre['score'] <= OVERNIGHT_BLOCK:
                reason = '隔夜缺資料或 ≤ −1.5%，當天不買；Manus 進場延後不取消'
            elif name == 'GPT':
                checks = gpt_checks(bar, levels)
                reason = '；'.join(f"{label} {'通過' if passed else '未過'}" for label, passed in zip(('回測', '彈回', '價格'), checks)) + f"（低 {bar['low']:.2f}／收 {bar['close']:.2f}）"
                if all(checks):
                    action = '加碼' if position else '買'
            elif pending == '買' and (not position or position['batches'] < 2 and manus_entry(previous) and previous['close'] >= position['price'] and bar['close'] >= position['price']):
                action, reason = ('加碼' if position else '買'), '執行收盤完整進場條件；第二段不低於成本'
            if bar and action in ('買', '加碼', '賣'):
                price = bar['close']
                shares = position['shares'] if action == '賣' else affordable(cash*(MANUS_FIRST if name == 'Manus' and not position else 1), price, GPT_BATCH if name == 'GPT' else None)
                if shares:
                    gross = sim.money(price*shares)
                    commission = sim.fee(price*shares)
                    tax = sim.rounded_fee(gross*sim.SELL_TAX) if action == '賣' else 0.0
                    net = sim.money(gross-commission-tax if action == '賣' else gross+commission)
                    record = dict(date=target, time='09:30', action='賣' if action == '賣' else '買', label=action, price=price, shares=shares, amount=net, gross_amount=gross, fee=commission, tax=tax, pnl=None, reason=reason)
                    if action == '賣':
                        cash = sim.money(cash+net)
                        record.update(pnl=sim.money(net-position['cost']), total_pnl=sim.money(net-position['cost']+position['dividends']))
                        realized = sim.money(realized+record['pnl'])
                        closed.append(record)
                        position = None
                    else:
                        cash = sim.money(cash-net)
                        if position:
                            total = position['shares']+shares
                            position.update(price=(position['price']*position['shares']+price*shares)/total, shares=total, cost=sim.money(position['cost']+net), batches=position['batches']+1, l2=levels['l2'])
                        else:
                            position = dict(date=target, shares=shares, price=price, cost=net, dividends=0.0, batches=1, l2=levels['l2'])
                    records.append(record)
                    pending = None
                else:
                    action, reason = '觀望', '可用現金不足一股與費用，不成交'
            open_view = statement('open', target, action, [reason, f"09:30 收盤 {bar['close']:.2f}；所有成交共用既有費稅。" if bar else '成交價不以全天行情或下一根 K 代替。'], view['watch'])
            sessions.append(dict(date=target, stages=dict(close=copy.deepcopy(view), premarket=pre_view, open=open_view)))
            mark = day['close'] if day else bar['close'] if bar else previous['close']
            market = sim.money(mark*position['shares']) if position else 0.0
            equity.append(dict(date=target, assets=sim.money(cash+market), cash=cash, market_value=market, realized_pnl=realized, unrealized_pnl=sim.money(market-position['cost']) if position else 0.0, dividends=dividend_total))
        if day:
            levels = gpt_levels(day, previous or day)
            if target < sim.START:
                pending = None
            if exit_reason(name, day, position):
                pending = '賣'
            elif name == 'Manus' and pending != '賣' and manus_entry(day) and (not position or position['batches'] < 2 and day['close'] >= position['price']):
                pending = '買'
            views[target] = close_view(name, day, levels, position, pending)
            before, previous = previous, day
    if not equity:
        equity.append(sim.initial_equity())
    last = equity[-1]
    summary = dict(last, return_pct=(last['assets']/sim.INITIAL_CASH-1)*100, trade_count=sum(r['action'] in ('買', '賣') for r in records), closed_trades=len(closed), win_rate=sum(r['total_pnl']>0 for r in closed)/len(closed)*100 if closed else None)
    target = timeline['target_date']
    current = next((x['stages'] for x in reversed(sessions) if x['date'] == target), None)
    if current is None:
        latest = views[days[-1]['date']]
        ready = now >= datetime.fromisoformat(target+'T08:45:00').replace(tzinfo=sim.TZ)
        pre = sim.premarket(overnight, target, dict(buy_zone=[0, 0], sell_zone=[0, 0])) if ready else dict(ready=False, reason='08:45 待更新', score=None)
        current = dict(close=latest, premarket=statement('premarket', target, '觀望' if pre['ready'] else '資料不足', [f"隔夜分數 {pre['score']:+.2f}%；≤ {OVERNIGHT_BLOCK}% 時當天不買。" if pre['ready'] else pre['reason'], 'GPT 以隔夜分數代替原話的盤前試撮價。' if name == 'GPT' else '延後進場不取消；出場優先，等有效 09:30 K。'], latest['watch']), open=statement('open', target, '觀望', ['09:30 待決定，未來行情不提前使用。', '等待有效 09:00～09:30 K 棒。'], latest['watch']))
    return dict(summary=summary, position=position, records=records, equity=equity, sessions=sessions, closes=[v for k,v in views.items() if k >= sim.START], current=current)


def claude_stages(close, pre, decision, target):
    watch = [{'label': '買價下緣', 'price': close['buy_zone'][0]}, {'label': '買價上緣', 'price': close['buy_zone'][1]}, {'label': '賣價下緣', 'price': close['sell_zone'][0]}]
    return dict(close=statement('close', close['date'], close['side'], [close['reason'], f"買價 {close['buy_zone'][0]:.2f}～{close['buy_zone'][1]:.2f}；賣價 {close['sell_zone'][0]:.2f}～{close['sell_zone'][1]:.2f}。"], watch),
                premarket=statement('premarket', target, '觀望' if pre['ready'] else '資料不足', [pre['reason'], f"隔夜分數 {pre['score']:+.2f}%" if pre.get('score') is not None else '盤前資料待更新。'], watch),
                open=statement('open', target, '資料不足' if '資料不足' in decision['reason'] else decision['side'] if decision['side'] in ('買', '賣') else '觀望', [decision['reason'], f"09:30 價格 {decision['price']:.2f} 元。" if decision.get('price') else '等待有效 09:00～09:30 K 棒。'], watch))


def build_panel(state, payload, intraday, overnight, now=None):
    now = now or datetime.now(sim.TZ)
    days = momentum(sim.indicators([r for r in payload['prices'] if sim.closed_day(r['date'], now)], payload['dividends']))
    timeline = dict(state['timeline'], events={e['date']: e['amount'] for e in payload['dividends']})
    accounts = {name: replay(name, days, intraday, overnight, now, timeline) for name in ('GPT', 'Manus')}
    t = state['timeline']
    accounts['Claude'] = {k: copy.deepcopy(state[k]) for k in ('summary', 'position', 'records', 'equity')}
    accounts['Claude'].update(current=claude_stages(t['close'], t['premarket'], t['decision'], t['target_date']), sessions=[dict(date=x['date'], stages=claude_stages(x['close'], x['premarket'], x['decision'], x['date'])) for x in state['sessions']], closes=[claude_stages(x, dict(ready=False, reason='待盤前'), dict(side='觀望', reason='待 09:30'), x['date'])['close'] for x in state['signals']])
    notes = {}
    for name in ('GPT', 'Manus'):
        files = sorted((sim.ROOT/'data'/'notes').glob(f'*_{name.lower()}.md'))
        notes[name] = dict(file=files[-1].name, text=files[-1].read_text(encoding='utf-8')) if files else dict(file='', text='尚無原話附件')
    return dict(start=sim.START, as_of=state['as_of'], valuation_date=state['valuation_date'], target_date=t['target_date'], active=t['active'], colors=COLORS, accounts=accounts, notes=notes,
                disclosure='GPT／Manus 帳戶是 Claude 依其原話規則化的模擬，非該 AI 即時判斷；非投資建議。GPT 以隔夜分數代替盤前試撮價，出場為補充規則。',
                interpretation='Manus 第二段須之後任一收盤日完整進場條件仍成立，且收盤及成交價均不低於均價；延後的首段委託保留，出場優先。RSI 使用 Wilder 平滑，並非原話的 0.0。')


def write_panel(state, payload, intraday, overnight, now=None):
    panel = build_panel(state, payload, intraday, overnight, now)
    (sim.ROOT/'data'/'panel.json').write_text(json.dumps(panel, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    return json.dumps(panel, ensure_ascii=False, allow_nan=False).replace('<', '\\u003c')


if __name__ == '__main__':
    write_panel(sim.read_cache('state', {}), sim.read_cache('prices', {}), sim.read_cache('intraday_0056', {}), sim.read_cache('overnight', {}))
