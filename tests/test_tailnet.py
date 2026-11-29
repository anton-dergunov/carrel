import pytest

from carrel import tailnet
from carrel.tailnet import Tailnet

NAME = "laptop.example.ts.net"
READER = "reader@example.com"
NO_NAME = {}
NO_USER = {"Self": {"DNSName": f"{NAME}.", "UserID": 7}, "User": None}
BOTH = {
    "Self": {"DNSName": f"{NAME}.", "UserID": 7},
    "User": {"7": {"LoginName": "Reader@Example.com"}},
}
SERVED = {"Web": {f"{NAME}:8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8517"}}}}}


@pytest.fixture
def says(monkeypatch):
    """What `tailscale status` says, in order; the last of them from then on."""
    answers = []

    def status(*args):
        if args == ("serve", "status"):
            return SERVED
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(tailnet, "_status", status)
    monkeypatch.setattr(tailnet, "FIRST_WAIT_S", 0)
    monkeypatch.setattr(tailnet, "LONGEST_WAIT_S", 0)
    return answers


def test_nobody_is_known_while_tailscale_is_down(says):
    says.append(NO_NAME)
    net = Tailnet(8517)
    net.look()
    assert (net.known, net.hosts, net.logins, net.url) == (False, set(), frozenset(), None)


def test_a_name_without_its_user_admits_nobody_yet(says):
    says.append(NO_USER)
    net = Tailnet(8517)
    net.look()
    assert (net.known, net.hosts, net.logins) == (False, {NAME}, frozenset())


def test_the_mac_s_user_is_the_reader(says):
    says.append(BOTH)
    net = Tailnet(8517)
    net.look()
    assert (net.known, net.hosts, net.logins) == (True, {NAME}, {READER})
    assert net.url == f"https://{NAME}:8443/"


def test_a_carrel_on_another_port_is_not_the_one_published(says):
    says.append(BOTH)
    net = Tailnet(8600)
    net.look()
    assert net.known and net.url is None


def test_the_logins_given_are_the_only_ones(says):
    says.append(BOTH)
    net = Tailnet(8517, ["Them@Example.com"])
    net.look()
    assert net.logins == {"them@example.com"}


def test_what_tailscale_said_is_kept_when_it_goes_away(says):
    says.extend([BOTH, NO_NAME])
    net = Tailnet(8517)
    net.look()
    net.look()
    assert (net.known, net.hosts, net.logins) == (True, {NAME}, {READER})
    assert net.url == f"https://{NAME}:8443/"


async def test_it_is_asked_until_it_has_said_both(says):
    says.extend([NO_NAME, ValueError("half an answer"), NO_USER, BOTH])
    net = Tailnet(8517)
    net.look()
    await net.look_until_known()
    assert (net.hosts, net.logins) == ({NAME}, {READER})
    assert len(says) == 1  # every answer was needed, and it ended at the last


async def test_it_is_not_asked_again_once_known(says):
    says.append(BOTH)
    net = Tailnet(8517)
    net.look()
    says[:] = [AssertionError("asked again")]
    await net.look_until_known()
