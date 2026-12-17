from rb_magpie.ratelimit import HostRateLimiter


class Clock:
    def __init__(self):
        self.now = 100.0
        self.slept = []

    def time(self):
        return self.now

    def sleep(self, s):
        self.slept.append(s)
        self.now += s


def test_spaces_requests_per_host():
    clock = Clock()
    limiter = HostRateLimiter(1.0, clock=clock.time, sleep=clock.sleep)
    assert limiter.wait("a") == 0
    assert limiter.wait("a") == 1.0
    assert limiter.wait("b") == 0  # other hosts are independent
    clock.now += 5
    assert limiter.wait("a") == 0


def test_per_host_override_and_slow_down():
    limiter = HostRateLimiter(1.0, per_host={"slow": 3.0})
    assert limiter.interval_for("slow") == 3.0
    assert limiter.slow_down("slow") == 6.0
    assert limiter.slow_down("slow", ceiling=8) == 8
