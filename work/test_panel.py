"""三方會診驗收：使用可手算行情，避免網路資料修訂影響測試。"""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from datetime import datetime
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import panel
import sim


def day(date, close=40, **kwargs):
    return dict(date=date, open=close, high=close+1, low=close-1, close=close,
                cumulative_dividend=0, ma5=39, ma20=38, rsi=60, macd=1,
                macd_signal=0.5, **kwargs)


def replay(name, rows, bars, score=0, events=None):
    intraday = {str(i):dict(date=d, time='09:00', available_at=d+'T09:30:00+08:00', open=c, close=c, low=l, high=c+1) for i,(d,c,l) in enumerate(bars)}
    pre = dict(ready=True, score=score, reason='測試隔夜資料')
    timeline = dict(events=events or {}, target_date=sim.next_weekday(rows[-1]['date']))
    with patch.object(sim, 'premarket', return_value=pre), patch.object(sim, 'START', '2026-09-08'):
        return panel.replay(name, rows, intraday, {}, datetime(2026,9,15,15,tzinfo=sim.TZ), timeline)


class PanelTests(unittest.TestCase):
    def test_reset_keeps_cash_and_excludes_old_trades(self):
        now = datetime(2026, 12, 5, 13, tzinfo=sim.TZ)
        payload = sim.read_cache('prices', {})
        bars = sim.read_cache('intraday_0056', {})
        overnight = sim.read_cache('overnight', {})
        original = copy.deepcopy(payload)
        state = sim.simulate(payload, bars, overnight, now)
        result = panel.build_panel(state, payload, bars, overnight, now)
        self.assertEqual(payload, original)
        self.assertEqual(state['start'], '2026-12-05')
        self.assertEqual(state['timeline']['target_date'], '2026-12-07')
        self.assertEqual(state['fills'], [])
        for account in result['accounts'].values():
            self.assertIsNone(account['position'])
            self.assertEqual(account['records'], [])
            self.assertEqual(account['summary']['cash'], 60000)
            self.assertEqual(account['summary']['assets'], 60000)
            for key in ('market_value', 'realized_pnl', 'unrealized_pnl', 'dividends',
                        'return_pct', 'trade_count', 'closed_trades'):
                self.assertEqual(account['summary'][key], 0)
            self.assertEqual(account['equity'], [sim.initial_equity()])

    def test_gpt_three_gates(self):
        levels = dict(l2=40, retest=40.2, ceiling=40.32)
        base = dict(low=40, close=40.2)
        self.assertEqual(panel.gpt_checks(base,levels),[True,True,True])
        for bar,index in [(dict(low=40.21,close=40.3),0),(dict(low=39.8,close=40.1),0),(dict(low=40,close=40.1),1),(dict(low=40,close=40.4),2)]:
            self.assertFalse(panel.gpt_checks(bar,levels)[index])

    def test_rsi_wilder(self):
        for prices,expected in [(range(1,31),100),(range(31,1,-1),0),([40]*30,50)]:
            rows=[dict(close=p,cumulative_dividend=0) for p in prices]
            result=panel.momentum(rows)
            self.assertIsNone(result[13]['rsi'])
            self.assertEqual(result[-1]['rsi'],expected)
        prices=[40,41,40,42,41,43,42,44,43,45,44,46,45,47,46,48]
        result=panel.momentum([dict(close=p,cumulative_dividend=0) for p in prices])
        gain=sum(max(b-a,0) for a,b in zip(prices[:14],prices[1:15]))/14
        loss=sum(max(a-b,0) for a,b in zip(prices[:14],prices[1:15]))/14
        gain=(gain*13+2)/14;loss=loss*13/14
        self.assertAlmostEqual(result[-1]['rsi'],100-100/(1+gain/loss))

    def test_manus_two_entries_and_profit(self):
        rows=[day('2026-09-07'),day('2026-09-08'),day('2026-09-09'),day('2026-09-10',42),day('2026-09-11',42)]
        result=replay('Manus',rows,[(d,40 if d<'2026-09-11' else 42,39.9) for d in ('2026-09-08','2026-09-09','2026-09-10','2026-09-11')])
        trades=[r for r in result['records'] if r['action'] in ('買','賣')]
        self.assertEqual([r['action'] for r in trades],['買','買','賣'])
        self.assertEqual(trades[0]['shares'],748)
        self.assertEqual(trades[0]['amount'],29963)
        self.assertEqual(trades[1]['shares'],749)
        self.assertEqual(trades[-1]['date'],'2026-09-11')
        self.assertEqual(trades[-1]['shares'],1497)
        self.assertEqual(result['summary']['closed_trades'],1)
        self.assertGreater(trades[-1]['total_pnl'],0)

    def test_no_averaging_down(self):
        rows=[day('2026-09-07'),day('2026-09-08'),day('2026-09-09',39.9)]
        result=replay('Manus',rows,[('2026-09-08',40,39.9),('2026-09-09',39.9,39.8)])
        self.assertEqual(result['summary']['trade_count'],1)

    def test_trend_exit_next_day(self):
        rows=[day('2026-09-07'),day('2026-09-08',36),day('2026-09-09',36)]
        result=replay('Manus',rows,[('2026-09-08',40,39.9),('2026-09-09',36,35.9)])
        self.assertEqual([r['action'] for r in result['records']],['買','賣'])
        self.assertEqual(result['records'][-1]['price'],36)

    def test_missing_bar_and_deferred_order(self):
        rows=[day('2026-09-07'),day('2026-09-08'),day('2026-09-09')]
        for name in ('GPT','Manus'):
            result=replay(name,rows,[])
            self.assertEqual(result['summary']['trade_count'],0)
            self.assertEqual(result['summary']['assets'],60000)
            self.assertEqual(result['sessions'][0]['stages']['open']['conclusion'],'資料不足')
        rows[1]['rsi']=30
        result=replay('Manus',rows,[('2026-09-09',40,39.9)])
        self.assertEqual(result['records'][0]['date'],'2026-09-09')
        self.assertEqual(result['summary']['trade_count'],1)
        blocked=replay('Manus',rows,[('2026-09-08',40,39.9)],score=-1.5)
        self.assertEqual(blocked['summary']['trade_count'],0)

    def test_gpt_batch_exit_and_fees(self):
        rows=[day('2026-09-07'),day('2026-09-08'),day('2026-09-09'),day('2026-09-10',42),day('2026-09-11',42)]
        for r in rows:
            r['low']=40
            if r['close']==40:r['close']=40.2
        result=replay('GPT',rows,[('2026-09-08',40.2,40),('2026-09-09',40.2,40),('2026-09-10',40.2,40),('2026-09-11',42,41.8)])
        records=result['records']
        self.assertEqual([r['shares'] for r in records],[400,400,400,1200])
        self.assertEqual(records[-1]['action'],'賣')
        for r in records:
            self.assertEqual(r['fee'],sim.fee(r['price']*r['shares']))
            self.assertEqual(r['tax'],sim.rounded_fee(r['gross_amount']*sim.SELL_TAX) if r['action']=='賣' else 0)
        self.assertEqual(records[0]['fee'],23)
        self.assertEqual(records[-1]['tax'],50)
        self.assertEqual(records[-1]['amount'],50278)

    def test_gpt_stop_is_close_signal(self):
        pos=dict(shares=400,price=40,cost=16023,dividends=0,l2=40)
        self.assertIn('停損',panel.exit_reason('GPT',day('2026-09-08',39),pos))
        self.assertIsNone(panel.exit_reason('GPT',day('2026-09-08',39.3),pos))

    def test_dividend_entitlement(self):
        rows=[day('2026-09-07'),day('2026-09-08'),day('2026-09-09'),day('2026-09-10')]
        result=replay('Manus',rows,[('2026-09-08',40,39.9),('2026-09-09',40,39.9)],events={'2026-09-08':1,'2026-09-09':1})
        dividend=[r for r in result['records'] if r['action']=='配息']
        self.assertEqual(len(dividend),1)
        self.assertEqual(dividend[0]['amount'],748)
        self.assertEqual(dividend[0]['shares'],748)

    def test_future_data_cannot_change_past(self):
        state=sim.read_cache('state',{})
        payload=sim.read_cache('prices',{})
        bars=sim.read_cache('intraday_0056',{})
        overnight=sim.read_cache('overnight',{})
        now=datetime(2026,12,4,15,tzinfo=sim.TZ)
        before=panel.build_panel(state,payload,bars,overnight,now)
        payload=copy.deepcopy(payload);bars=copy.deepcopy(bars);overnight=copy.deepcopy(overnight)
        payload['prices'].append(dict(date='2027-01-04',open=1,high=999,low=1,close=999,volume=1))
        payload['dividends'].append(dict(date='2027-01-04',amount=50))
        bars['future']=dict(date='2027-01-04',time='09:00',available_at='2027-01-04T09:30:00+08:00',open=1,high=999,low=1,close=999)
        for symbol in sim.OVERNIGHT_WEIGHTS:
            overnight.setdefault(symbol,{})['future']=dict(available_at='2027-01-04T06:00:00+08:00',close=999,date='2027-01-03')
        after=panel.build_panel(state,payload,bars,overnight,now)
        for name in ('GPT','Manus'):
            for key in ('records','summary','equity','current'):
                self.assertEqual(before['accounts'][name][key],after['accounts'][name][key])

    def test_claude_unchanged_and_notes(self):
        state=sim.read_cache('state',{});before=copy.deepcopy(state)
        result=panel.build_panel(state,sim.read_cache('prices',{}),sim.read_cache('intraday_0056',{}),sim.read_cache('overnight',{}))
        self.assertEqual(state,before)
        for k in ('records','summary','equity','position'):
            self.assertEqual(result['accounts']['Claude'][k],state[k])
        for name in ('GPT','Manus'):
            self.assertEqual(result['notes'][name]['text'],(sim.ROOT/'data'/'notes'/f'2026-12-05_{name.lower()}.md').read_text())
        for account in result['accounts'].values():
            for session in account['sessions']:
                self.assertEqual(set(session['stages']),{'close','premarket','open'})
                for view in session['stages'].values():
                    self.assertTrue(2<=len(view['reasons'])<=4)


if __name__=='__main__':
    unittest.main(verbosity=2)
