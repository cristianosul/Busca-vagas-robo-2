import pytest

from app.ats_platforms import classify_ats_path, classify_ats_url, detect_ats_platform


@pytest.mark.parametrize(
    "host,platform,path,expected",
    [
        ("boards.greenhouse.io", "greenhouse", "/empresa", "listing"),
        ("boards.greenhouse.io", "greenhouse", "/empresa/jobs/123", "individual"),
        ("boards.greenhouse.io", "greenhouse", "/123", "individual"),
        ("jobs.lever.co", "lever", "/empresa", "listing"),
        ("jobs.lever.co", "lever", "/empresa/abc123", "individual"),
        ("jobs.ashbyhq.com", "ashby", "/empresa", "listing"),
        ("jobs.ashbyhq.com", "ashby", "/empresa/engenheiro-de-software", "individual"),
        ("careers.smartrecruiters.com", "smartrecruiters", "/empresa", "listing"),
        ("careers.smartrecruiters.com", "smartrecruiters", "/jobs/123456", "individual"),
        ("jobs.smartrecruiters.com", "smartrecruiters", "/Empresa/743999123456-analista", "individual"),
        ("empresa.myworkdayjobs.com", "workday", "/careers", "listing"),
        ("empresa.myworkdayjobs.com", "workday", "/careers/job/Brazil/Analista_R123", "individual"),
        ("apply.workable.com", "workable", "/empresa", "listing"),
        ("apply.workable.com", "workable", "/empresa/j/ABC123", "individual"),
        ("empresa.teamtailor.com", "teamtailor", "/jobs", "listing"),
        ("empresa.teamtailor.com", "teamtailor", "/jobs/123456", "individual"),
        ("empresa.recruitee.com", "recruitee", "/o/analista", "individual"),
        ("vempra.gupy.io", "gupy", "/", "listing"),
        ("vempra.gupy.io", "gupy", "/candidates/jobs/12345/apply", "individual"),
        ("portal.gupy.io", "gupy", "/jobs", "listing"),
    ],
)
def test_classifies_known_ats_routes(host, platform, path, expected):
    assert detect_ats_platform(host) == platform
    assert classify_ats_path(host, path) == expected


def test_rejects_lookalike_and_unlisted_domains():
    assert detect_ats_platform("boards.greenhouse.io.evil.example") is None
    assert detect_ats_platform("greenhouse.io.example") is None
    assert classify_ats_path("random.example", "/jobs/123") is None


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://jobs.lever.co/empresa/abc", "individual"),
        ("https://boards.greenhouse.io/empresa?gh_jid=12345", "individual"),
        ("https://vempra.gupy.io/candidates/jobs/12345/apply", "individual"),
        ("http://jobs.lever.co/empresa/abc", None),
        ("https://user:pass@jobs.lever.co/empresa/abc", None),
        ("https://jobs.lever.co:8443/empresa/abc", None),
    ],
)
def test_classify_ats_url_requires_safe_url_shape(url, expected):
    assert classify_ats_url(url) == expected
