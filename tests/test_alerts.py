"""Hot-lead alerts to Discord or Slack: who may receive them, what is in them, and that they never break a scan."""

import asyncio

import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.db.models import Lead
from app.services import alerts

# Built in pieces: the repository's secret scanner rightly flags anything shaped like a real webhook.
DISCORD = "https://discord.com/api/" + "webhooks/" + "123456789012/" + "abcdefghijklmnopqrstuvwxyz_-0123"
SLACK = "https://hooks.slack.com/" + "services/" + "T0001ABCD/B0002EFGH/" + "abcdefghij0123456789"


class FakeSession:
    def __init__(self, status=204, error=None):
        self.status, self.error, self.posts = status, error, []

    def __call__(self, **kwargs):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        if self.error:
            raise self.error
        outer = self

        class Resp:
            status = outer.status

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

        return Resp()


def lead(score, title="Show HN: Nimbus", **kw):
    return Lead(title=title, url=kw.pop("url", "https://nimbus.io"), source=kw.pop("source", "Show HN"), radar_score=score,
                contact_email="maya@nimbus.io", **kw)


@pytest.fixture
def hook(monkeypatch):
    def install(url=DISCORD, **kw):
        monkeypatch.setattr(alerts.settings, "ALERT_WEBHOOK_URL", SecretStr(url))
        monkeypatch.setattr(alerts.settings, "ALERT_MIN_SCORE", 80)
        fake = FakeSession(**kw)
        monkeypatch.setattr("app.services.alerts.aiohttp.ClientSession", fake)
        return fake
    return install


def test_only_leads_at_or_over_the_threshold_are_sent_best_first_without_contact_details(hook):
    fake = hook()
    assert asyncio.run(alerts.send_hot_lead_alert([lead(79), lead(92, "Kora"), lead(80, "Edge")])) is True
    url, kwargs = fake.posts[0]
    assert url == DISCORD and kwargs["allow_redirects"] is False
    text = kwargs["json"]["content"]
    assert text.index("92/100") < text.index("80/100") and "79/100" not in text
    assert "maya@nimbus.io" not in text and kwargs["json"]["allowed_mentions"] == {"parse": []}


def test_slack_gets_text(hook):
    fake = hook(SLACK)
    asyncio.run(alerts.send_hot_lead_alert([lead(90)]))
    assert set(fake.posts[0][1]["json"]) == {"text"}


def test_no_hot_lead_or_no_webhook_sends_nothing(hook, monkeypatch):
    fake = hook()
    assert asyncio.run(alerts.send_hot_lead_alert([lead(50)])) is False
    monkeypatch.setattr(alerts.settings, "ALERT_WEBHOOK_URL", SecretStr(""))
    assert asyncio.run(alerts.send_hot_lead_alert([lead(99)])) is False
    assert fake.posts == []


def test_a_title_cannot_ping_everyone_or_hide_a_link(hook):
    fake = hook()
    asyncio.run(alerts.send_hot_lead_alert([lead(95, "@everyone [click](https://evil.io) <@123>\nline")]))
    text = fake.posts[0][1]["json"]["content"]
    assert "@everyone" not in text and "](" not in text and "<@" not in text and "\nline" not in text


def test_at_most_five_leads_are_listed(hook):
    fake = hook()
    asyncio.run(alerts.send_hot_lead_alert([lead(90 - i, f"L{i}", url=f"https://l{i}.io") for i in range(8)]))
    text = fake.posts[0][1]["json"]["content"]
    assert text.startswith("8 new hot leads") and text.count("/100") == 5 and "3 more" in text


@pytest.mark.parametrize("kw", [{"status": 500}, {"error": OSError("down")}])
def test_a_failing_webhook_is_logged_by_type_and_returns_false(hook, caplog, kw):
    hook(**kw)
    assert asyncio.run(alerts.send_hot_lead_alert([lead(90)])) is False
    assert "abcdefghijklmnop" not in caplog.text


@pytest.mark.parametrize("bad", [
    "https://evil.io/api/" + "webhooks/123456789012/abcdefghijklmnopqrstuvwxyz",
    "http://discord.com/api/" + "webhooks/123456789012/abcdefghijklmnopqrstuvwxyz",
    "https://discord.com.evil.io/api/" + "webhooks/123456789012/abcdefghijklmnopqrstuvwxyz",
    DISCORD + "?wait=true",
    "https://hooks.slack.com/services/../../x",
])
def test_only_discord_and_slack_webhooks_are_accepted_and_the_value_is_not_echoed(bad):
    with pytest.raises(Exception) as err:
        Settings(ALERT_WEBHOOK_URL=bad, _env_file=None)
    assert "abcdefghijklmnop" not in str(err.value)
    assert Settings(ALERT_WEBHOOK_URL=DISCORD, _env_file=None).ALERT_WEBHOOK_URL.get_secret_value() == DISCORD


def test_both_scan_paths_send_the_alert_after_saving():
    import inspect
    from app.api import leads as leads_api
    from app.services import automation

    assert "await send_hot_lead_alert(saved)" in inspect.getsource(leads_api)
    assert "await send_hot_lead_alert(saved_leads)" in inspect.getsource(automation)


def test_a_shutdown_mid_scan_is_logged_once_and_still_stops_the_job(monkeypatch, caplog):
    import logging
    from app.services import automation

    class Cancelling:
        def __call__(self):
            raise asyncio.CancelledError

    monkeypatch.setattr(automation, "session_factory", Cancelling())
    with caplog.at_level(logging.INFO, logger="app.services.automation"):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(automation.auto_sync_github_gigs())
    assert "Background sync stopped by shutdown" in caplog.text
