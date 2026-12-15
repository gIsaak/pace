"""Root conftest, imported before any test module (and so before `pace.cli` attaches plugins): an installed
plugin must not change any test run, including the test folders of plugins themselves. Discovery finds nothing
here; `REAL_DISCOVER` is the real one, for the test that every installed plugin loads."""

import pace.plugins

REAL_DISCOVER = pace.plugins.discover
pace.plugins.discover = lambda: []
