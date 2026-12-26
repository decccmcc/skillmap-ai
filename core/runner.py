"""Test runner for the project, so `manage.py test` works from a clean checkout.

Two things otherwise get in the way of running the suite with no build step:

* `STORAGES` uses manifest static storage, which resolves every `{% static %}`
  through `staticfiles/staticfiles.json`. That file is written by
  `collectstatic` and is gitignored, so a fresh clone does not have one and any
  template render raises `ValueError: Missing staticfiles manifest entry`.
  Django forces `DEBUG = False` during tests, and the manifest is only consulted
  when `DEBUG` is off, so the suite is the one place this ever surfaces.
* `analyzer.helpers` logs a full extraction banner per call. Its level is picked
  from `DEBUG` while settings load, before the runner turns `DEBUG` off, so the
  banners bury the actual test output.

Production keeps manifest storage and the cache busting it buys; only the test
run swaps it out.
"""

import logging

from django.test.runner import DiscoverRunner
from django.test.utils import override_settings

# Plain storage: returns paths as written, with no manifest lookup.
TEST_STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}

# Loggers that are useful when developing but only noise under test, with the
# level each is raised to. pypdf warns about the deliberately corrupt PDFs the
# upload tests feed it, and analyzer.views logs the model failures the error
# tests simulate.
QUIET_UNDER_TEST = {
    'analyzer.helpers': logging.WARNING,
    'analyzer.views': logging.CRITICAL,
    'pypdf': logging.ERROR,
}


class SkillmapTestRunner(DiscoverRunner):
    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)

        self._storages_override = override_settings(STORAGES=TEST_STORAGES)
        self._storages_override.enable()

        self._saved_log_levels = {}
        for name, level in QUIET_UNDER_TEST.items():
            logger = logging.getLogger(name)
            self._saved_log_levels[name] = logger.level
            logger.setLevel(level)

    def teardown_test_environment(self, **kwargs):
        for name, level in self._saved_log_levels.items():
            logging.getLogger(name).setLevel(level)
        self._storages_override.disable()
        super().teardown_test_environment(**kwargs)
