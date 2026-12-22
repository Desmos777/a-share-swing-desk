"""Offline checks for the clean open-source strategy desk.

Tests use only in-memory SQLite or temporary directories and synthetic values.
They never download market data or open a real account database.
"""

from __future__ import annotations

import re
import sqlite3
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'swing'))

import desktop
import execution_rules
import maintenance
import market
import quant_tools as qt
import strategy_desk
import strategy_store


class AppContractTests(unittest.TestCase):
    def test_manual_is_read_from_docs(self):
        result = desktop.dispatch('manual', {})
        self.assertIn('A 股波段策略台', result['manual'])
        self.assertEqual(desktop.MANUAL, ROOT / 'docs' / 'USAGE.md')

    def test_frontend_loads_only_registered_local_assets(self):
        page = (ROOT / 'swing' / 'web' / 'index.html').read_text(encoding='utf-8')
        assets = set(re.findall(r'(?:src|href)="(/[^"]+)"', page))
        self.assertTrue({'/studio.js', '/tools.js', '/studio.css'} <= assets)
        self.assertTrue(assets <= set(desktop.ASSETS), assets - set(desktop.ASSETS))
        self.assertNotRegex(page, r'(?:src|href)="https?://')

    def test_active_strategy_plugin_is_registered(self):
        catalog = desktop.strategy_desk.REGISTRY.catalog()
        active = {item['key']: item for item in catalog}
        self.assertEqual(active['trend_ladder']['version'], '3.0')
        self.assertEqual(desktop.strategy_desk.REGISTRY.select().info()['key'], 'trend_ladder')


class PrivacyContractTests(unittest.TestCase):
    def test_error_log_keeps_only_action_and_exception_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous = maintenance.LOG
            maintenance.LOG = Path(tmp) / 'error.log'
            try:
                maintenance.record('study', RuntimeError('private marker 0123456789'))
                text = maintenance.LOG.read_text(encoding='utf-8')
            finally:
                maintenance.LOG = previous
        self.assertIn('| study | RuntimeError', text)
        self.assertNotIn('private marker', text)
        self.assertNotIn('0123456789', text)


class MarketBootstrapTests(unittest.TestCase):
    def test_seed_creates_empty_schema_without_bundled_data(self):
        with sqlite3.connect(':memory:') as db:
            market.seed(db)
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for name in ('calendar', 'bars', 'quotes', 'price_checks', 'sync', 'reports', 'listings', 'pools'):
                self.assertIn(name, tables)
            self.assertEqual(db.execute('SELECT count(*) FROM bars').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM calendar').fetchone()[0], 0)
            market.seed(db)  # idempotent schema migration path

    def test_calendar_bootstrap_ignores_invalid_and_future_dates(self):
        today = market.now().date()
        fake = [
            {'day': (today - timedelta(days=2)).isoformat()},
            {'day': (today - timedelta(days=1)).isoformat()},
            {'day': today.isoformat()},
            {'day': (today + timedelta(days=1)).isoformat()},
            {'day': 'not-a-date'},
        ]
        calls = []
        original = market.sources.sina_kline

        def fake_kline(*args, **kwargs):
            calls.append((args, kwargs))
            return fake

        market.sources.sina_kline = fake_kline
        try:
            with sqlite3.connect(':memory:') as db:
                market.seed(db)
                result = market.ensure_calendar(db)
                self.assertEqual(result, today.isoformat())
                self.assertEqual(db.execute('SELECT count(*) FROM calendar').fetchone()[0], 3)
                # A recent calendar is reused without another network request.
                market.ensure_calendar(db)
                self.assertEqual(len(calls), 1)
        finally:
            market.sources.sina_kline = original

    def test_units_at_market_boundary(self):
        self.assertEqual(market.fen('19.05'), 1905)
        self.assertEqual(market.hlc3_amount(1100, 1000, 1050, 100), 105000.0)
        self.assertEqual(market.tencent_lots('688001', 200), 2)
        self.assertEqual(market.tencent_lots('600000', 200), 200)


class RuleTests(unittest.TestCase):
    def test_board_and_price_limit_rules(self):
        self.assertEqual(execution_rules.board_rule('688001'), ('科创板', 20, 200))
        self.assertEqual(execution_rules.board_rule('300001'), ('创业板', 20, 100))
        self.assertEqual(execution_rules.board_rule('920001'), ('北交所', 30, 100))
        self.assertEqual(execution_rules.board_rule('600000'), ('沪深主板', 10, 100))
        self.assertEqual(execution_rules.price_band(1000, '600000'), (900, 1100))

    def test_fees_and_ticket_limits(self):
        self.assertEqual(execution_rules.fee(1_000_000, '买'), 510)
        self.assertEqual(execution_rules.fee(1_000_000, '卖'), 1010)
        ok = execution_rules.check_ticket('买', 1000, 1000, 0, 10_000_000, 0,
                                          10_000_000, 0, 0, 0, '', 1, 100)
        self.assertEqual(ok, '')
        too_big = execution_rules.check_ticket('买', 3000, 1000, 0, 10_000_000, 0,
                                               10_000_000, 0, 0, 0, '', 1, 100)
        self.assertIn('20%', too_big)
        t_plus_one = execution_rules.check_ticket('卖', 1000, 1000, 500, 10_000_000, 0,
                                                   10_000_000, 0, 0, 0, '', 1, 100)
        self.assertIn('T+1', t_plus_one)
        star_lot = execution_rules.check_ticket('买', 100, 1000, 0, 10_000_000, 0,
                                                10_000_000, 0, 0, 0, '', 1, 200)
        self.assertIn('200', star_lot)


class SnapshotStoreTests(unittest.TestCase):
    def test_default_config_round_trip_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'strategy_desk.sqlite3'
            with strategy_store.connect(strategy_desk.REGISTRY, path) as store:
                state = store.read()
                self.assertEqual(state['config']['key'], 'trend_ladder')
                self.assertEqual(state['config']['version'], '3.0')
                self.assertEqual(state['config']['nav'], 10_000_000)
                config = strategy_store.configure(store.registry, dict(
                    key='trend_ladder', params={}, version='3.0', nav='100000.00',
                    cash='80000.00', peak='120000.00', boards=['沪深主板', '创业板']))
                store.update(state['revision'], config=config)
                updated = store.read()
                self.assertEqual(updated['config']['cash'], 8_000_000)
                self.assertEqual(updated['config']['boards'], ['沪深主板', '创业板'])
                with self.assertRaises(ValueError):
                    strategy_store.configure(store.registry, dict(
                        key='trend_ladder', params={}, version='3.0', nav='100000.00',
                        cash='120000.00', peak='120000.00', boards=['沪深主板']))
                with store.db:
                    store.db.execute("UPDATE snapshots SET payload='{}' WHERE id=(SELECT max(id) FROM snapshots)")
                with self.assertRaises(ValueError) as caught:
                    store.read()
                self.assertIn('D02', str(caught.exception))


class ToolWorkbenchTests(unittest.TestCase):
    def test_builtins_are_discoverable_without_optional_xgboost(self):
        registry = qt.default_registry()
        names = set(registry.names())
        self.assertIn('strategy.swing_wave', names)
        self.assertIn('strategy.topk_equal_weight', names)
        self.assertIn('model.xgboost', names)
        self.assertEqual(len(qt.factor_catalog()), 21)
        self.assertIn('factor.momentum_20', {item.name for item in qt.factor_catalog()})


if __name__ == '__main__':
    unittest.main()
