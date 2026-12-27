from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import pytz
import yaml

from ukbot import util


class TestUtilities(TestCase):
    def test_unix_time_handles_offsets_and_fractional_seconds(self):
        offset = timezone(timedelta(hours=1))
        self.assertEqual(util.unix_time(datetime(1970, 1, 1, 1, tzinfo=offset)), 0)
        before_epoch = datetime(1969, 12, 31, 23, 59, 59, 500000, tzinfo=pytz.utc)
        self.assertEqual(util.unix_time(before_epoch), -0.5)

    def test_cleanup_input_removes_comments_and_control_characters(self):
        text = '  blå<!-- note -->\x00\u200b雪<!-- hidden -->\t!  '
        self.assertEqual(util.cleanup_input(text), 'blå雪!')
        self.assertEqual(util.cleanup_input('  \n '), '')
        self.assertIsNone(util.cleanup_input(None))
        self.assertEqual(util.cleanup_input(42), 42)

    def test_merge_preserves_unmodified_keys_and_leaves_base_intact(self):
        base = {'rules': {'points': 1, 'tags': ['article']}}
        merged = util.merge(base, {'rules': {'points': 2}, 'new': {'enabled': True}})
        self.assertEqual(merged, {
            'rules': {'points': 2, 'tags': ['article']},
            'new': {'enabled': True},
        })
        merged['rules']['tags'].append('edit')
        self.assertEqual(base, {'rules': {'points': 1, 'tags': ['article']}})


class TestLoadConfig(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = Path(folder.name) / 'contest.yml'

    def load(self, text):
        self.config.write_text(text, encoding='utf-8')
        with self.config.open(encoding='utf-8') as fp:
            return util.load_config(fp)

    def test_relative_base_and_timezone_conversion(self):
        base = self.config.with_name('base.yml')
        base.write_text('wiki_timezone: Europe/Oslo\nrules: {points: 1, limit: 10}\n',
                        encoding='utf-8')
        with self.assertLogs('ukbot.util', level='INFO') as logs:
            config = self.load('_extends: base.yml\nserver_timezone: UTC\nrules: {points: 2}\n')
        self.assertEqual(config['rules'], {'points': 2, 'limit': 10})
        self.assertEqual(config['wiki_timezone'], pytz.timezone('Europe/Oslo'))
        self.assertEqual(config['server_timezone'], pytz.utc)
        self.assertIn(str(base), '\n'.join(logs.output))

    def test_missing_base(self):
        with self.assertRaises(FileNotFoundError):
            self.load('_extends: missing.yml')

    def test_invalid_yaml(self):
        with self.assertRaises(yaml.YAMLError):
            self.load('rules: [')

    def test_unknown_timezone(self):
        with self.assertRaises(pytz.UnknownTimeZoneError):
            self.load('wiki_timezone: Invalid/Zone')


class TestParseInfobox(TestCase):
    def setUp(self):
        self.config = {
            'wiki_timezone': pytz.utc,
            'templates': {
                'infobox': {
                    'name': 'Contest', 'start': 'from', 'end': 'to',
                    'organizer': 'hosts', 'winner': 'vinner',
                },
                'commonargs': {'year': 'year', 'week': 'week', 'week2': 'until'},
            },
        }

    def parse(self, params):
        return util.parse_infobox('{{Contest|' + params + '}}', 'Bruker', self.config)

    def test_single_iso_week_starts_in_previous_calendar_year(self):
        for suffix in ('', '|until=', '|until=<!-- optional -->'):
            with self.subTest(suffix=suffix):
                result = self.parse('year=2020|week=1' + suffix)
                self.assertEqual(result['start_time'], datetime(2019, 12, 30, tzinfo=pytz.utc))
                self.assertEqual(result['end_time'], datetime(2020, 1, 5, 23, 59, 59, tzinfo=pytz.utc))
                self.assertEqual(result['organizers'], [])
                self.assertEqual(result['awards'], [])

    def test_multiple_weeks_and_localized_parameters(self):
        self.config['awards'] = {'gold': {'winner': True}, 'silver': {}, 'bronze': {}}
        result = self.parse(
            'year=2024|week=1|until=2|hosts=[[Bruker:Ada|A]] and [[User:Bo]]'
            '|gold=Vinner|silver=100&nbsp;points|bronze=invalid')
        self.assertEqual(result['end_time'], datetime(2024, 1, 14, 23, 59, 59, tzinfo=pytz.utc))
        self.assertEqual(result['organizers'], ['Ada', 'Bo'])
        self.assertEqual(result['awards'], [['gold', 'winner', 0], ['silver', 'pointlimit', 100]])

    def test_explicit_dates_across_daylight_saving_change(self):
        self.config['wiki_timezone'] = pytz.timezone('Europe/Oslo')
        result = self.parse('from=2024-03-31|to=2024-03-31')
        self.assertEqual(result['start_time'], datetime(2024, 3, 30, 23, tzinfo=pytz.utc))
        self.assertEqual(result['end_time'], datetime(2024, 3, 31, 21, 59, 59, tzinfo=pytz.utc))

    def test_points_without_winner_warns(self):
        self.config['awards'] = {'gold': {'winner': True}, 'silver': {}}
        with self.assertLogs('ukbot.util', level='WARNING') as logs:
            result = self.parse('year=2024|week=1|gold=|silver=50')
        self.assertEqual(result['awards'], [['silver', 'pointlimit', 50]])
        self.assertIn('Found no winner award', logs.output[0])

    def test_invalid_date(self):
        with self.assertRaises(ValueError):
            self.parse('from=2023-02-29|to=2023-03-01')
