from dataclasses import replace
from datetime import timedelta

from support.fake_source import FAKE_INFO, FakeSource


class Bad(FakeSource):
    info = replace(
        FAKE_INFO, id="bad", supported_filters=frozenset({"query"}), feed_interval=timedelta(hours=1)
    )
