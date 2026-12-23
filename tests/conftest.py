"""On GitHub, say on the run's own page which test failed and why: the full log is only for people who are signed in."""

import os


def pytest_runtest_logreport(report):
    if not (report.failed and os.environ.get("GITHUB_ACTIONS")):
        return
    path, line, _ = report.location
    crash = getattr(report.longrepr, "reprcrash", None)
    last = getattr(getattr(report.longrepr, "reprtraceback", None), "reprentries", None) or []
    why = "\n".join(filter(None, [f"{crash.path}:{crash.lineno} {crash.message}" if crash else str(report.longrepr)[-1500:],
                                  "\n".join(last[-1].lines[-12:]) if last and hasattr(last[-1], "lines") else ""]))
    esc = lambda s: s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")  # noqa: E731
    print(f"\n::error file={path},line={(line or 0) + 1},title={esc(report.nodeid).replace(':', '%3A').replace(',', '%2C')}::{esc(why[:3000])}")
