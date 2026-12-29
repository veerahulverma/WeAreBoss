"""Tests of the calculation behind the Speed page. Run from the main folder: python3 -m unittest discover tests"""

import itertools
import os
import sys
import unittest

sys.dont_write_bytecode = True  # the plugin folder is copied to servers as it is
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'plugin'))
import speedmath as sm  # noqa: E402

PROFILES = ('fast', 'balanced', 'busy')


def server(**changes):
    """A usual server: 8 GB, 4 processors, SSD, 20 sites."""
    f = dict(
        ram=8192, cpus=4, ssd=True, other=600, system=900, threaded=True, web=4, limit=16, pools=20,
        versions=['81', '82'], php=60, lowest=5, db=True, data=2000, tables=1500, peak=40, young=False,
        conn=151, files=40000, keep=100, pool=128, mysql=False,
    )
    f.update(changes)
    return f


def servers():
    """Very small to large servers, with both Apache modes, with and without a database, few and many sites."""
    for ram, threaded, db, pools, ssd in itertools.product(
        (1024, 2048, 4096, 8192, 32768, 131072), (True, False), (True, False), (0, 1, 20, 300), (True, False)
    ):
        yield server(
            ram=ram, cpus=max(1, ram // 4096), other=ram // 16, system=min(900, ram // 4), threaded=threaded,
            limit=16 if threaded else 256, web=4 if threaded else 15, db=db, pools=pools, ssd=ssd,
            versions=['82'] if pools else [], data=ram // 4,
        )


def about(f, key):
    return '%s on %s' % (key, {k: f[k] for k in ('ram', 'threaded', 'db', 'pools', 'ssd')})


class Profiles(unittest.TestCase):
    def test_every_profile_passes_the_check_for_own_values(self):
        for f in servers():
            for key in PROFILES:
                with self.subTest(about(f, key)):
                    values, _info = sm.profile(f, key)
                    sm.check(f, values, key)

    def test_a_profile_for_more_visitors_never_gets_fewer_places(self):
        for f in servers():
            with self.subTest(about(f, 'all')):
                places = [sm.profile(f, key)[0]['apache_max'] for key in PROFILES]
                php = [sm.profile(f, key)[1]['php'] for key in PROFILES]
                self.assertEqual(places, sorted(places))
                self.assertEqual(php, sorted(php))

    def test_fits_means_that_the_memory_is_enough(self):
        for f in servers():
            for key in PROFILES:
                with self.subTest(about(f, key)):
                    values, info = sm.profile(f, key)
                    need = sm.total(sm.budget(f, values, info['php'], sm.one_php(f, key)))
                    self.assertEqual(info['fits'], need <= f['ram'])

    def test_a_server_from_4_gb_fits(self):
        for f in servers():
            if f['ram'] >= 4096:
                for key in PROFILES:
                    with self.subTest(about(f, key)):
                        self.assertTrue(sm.profile(f, key)[1]['fits'])

    def test_only_what_the_server_has_gets_values(self):
        values, _info = sm.profile(server(db=False, pools=0, versions=[]), 'balanced')
        self.assertFalse([k for k in values if not k.startswith('apache_')])

    def test_a_data_cache_that_is_nearly_right_stays(self):
        calculated = sm.profile(server(pool=0), 'balanced')[0]['db_pool']
        near = int(calculated * 1.1)
        self.assertEqual(sm.profile(server(pool=near), 'balanced')[0]['db_pool'], near)
        self.assertEqual(sm.profile(server(pool=calculated * 3), 'balanced')[0]['db_pool'], calculated)


class Refused(unittest.TestCase):
    def setUp(self):
        self.f = server()
        self.values, _info = sm.profile(self.f, 'balanced')

    def refused(self, f=None, **changes):
        with self.assertRaises(ValueError):
            sm.check(f or self.f, dict(self.values, **changes))

    def test_usual_values_are_accepted(self):
        sm.check(self.f, self.values)

    def test_numbers_outside_the_range(self):
        for key, (_group, _name, _unit, low, high, _why) in sm.SPEC.items():
            if key in self.values:
                with self.subTest(key):
                    self.refused(**{key: low - 1})
                    self.refused(**{key: high + 1})

    def test_values_that_are_not_whole_numbers(self):
        for wrong in (5.5, '5', None, True):
            with self.subTest(repr(wrong)):
                self.refused(apache_keep=wrong)

    def test_more_visitors_than_apache_can_switch_to(self):
        self.refused(apache_limit=1)

    def test_more_php_processes_ready_than_allowed(self):
        self.refused(fpm_children=2, fpm_ready=3)
        self.refused(f=server(lowest=1), fpm_ready=2)

    def test_fewer_database_connections_than_were_used(self):
        self.refused(f=server(peak=200), db_conn=200)

    def test_a_data_cache_larger_than_the_memory_allows(self):
        self.refused(db_pool=int(self.f['ram'] * 0.7) + 1)

    def test_far_more_memory_than_the_server_has(self):
        self.refused(fpm_children=5000, apache_max=400)

    def test_somewhat_too_much_memory_is_a_warning(self):
        f, children = self.f, self.values['fpm_children']
        while sm.total(sm.budget(f, self.values, *sm.planned(f, dict(self.values, fpm_children=children), 'custom'))) <= f['ram']:
            children += 1
        self.assertTrue(any('very slow' in w for w in sm.check(f, dict(self.values, fpm_children=children))))


class Helpers(unittest.TestCase):
    def test_rounding(self):
        self.assertEqual(sm.down(299, 25), 275)
        self.assertEqual(sm.tens_up(41), 50)
        self.assertEqual(sm.tens_up(50), 50)

    def test_power_of_two(self):
        self.assertEqual([sm.power(x, 16, 64) for x in (1, 20, 30, 60, 5000)], [16, 16, 32, 64, 64])

    def test_memory_in_words(self):
        self.assertEqual(sm.gb(512), '512 MB')
        self.assertEqual(sm.gb(1536), '1.5 GB')


if __name__ == '__main__':
    unittest.main()
