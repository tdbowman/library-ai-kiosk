#!/usr/bin/env python3
"""
Polite crawling: robots.txt rules and a per-host delay between requests.

Every script that loads pages from the library website in a browser
(crawl_to_cache.py, nightly_refresh.py) shares one Politeness object per run,
so the website sees at most one request per Crawl-delay per host, however many
code paths are fetching. Springshare sites ask for 10 seconds.

Usage:
    polite = Politeness()
    if await polite.wait(url):      # sleeps as needed; False = robots.txt says no
        ... load the page ...
"""

import asyncio
import time
import urllib.robotparser
from urllib.parse import urlparse

import httpx

from map_library_site import USER_AGENT, DEFAULT_DELAY


class Politeness:
    """
    robots.txt checks and per-host crawl delay for browser page loads.

    Share ONE instance for all requests in a run, so the site sees at most one
    request per Crawl-delay per host no matter which code path makes it.
    """

    def __init__(self):
        """Start with no robots.txt loaded and no request history."""
        self.robots, self.last = {}, {}   # host -> parsed robots.txt / time of last request

    def _rp(self, host: str) -> urllib.robotparser.RobotFileParser:
        """
        Fetch and cache robots.txt for a host.

        Args:
            host: Host name, e.g. "research.dom.edu".

        Returns:
            The parsed rules; an unreadable robots.txt allows everything.
        """
        if host not in self.robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                rp.parse(httpx.get(f"https://{host}/robots.txt", timeout=20,
                                   headers={"User-Agent": USER_AGENT}).text.splitlines())
            except Exception:
                rp.parse([])
            self.robots[host] = rp
        return self.robots[host]

    async def wait(self, url: str) -> bool:
        """
        Sleep until this host's crawl delay has passed, then record the request.

        Args:
            url: The page about to be loaded.

        Returns:
            False if robots.txt disallows the URL (the caller should skip it), else True.
        """
        host = urlparse(url).netloc.lower()
        rp = self._rp(host)
        if not rp.can_fetch(USER_AGENT, url):
            return False
        delay = rp.crawl_delay(USER_AGENT) or DEFAULT_DELAY
        gap = self.last.get(host, 0) + delay - time.time()
        if gap > 0:
            await asyncio.sleep(gap)
        self.last[host] = time.time()
        return True
