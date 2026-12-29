import json

import pytest

from rolewatch.feeds import InvalidFeed, matches, parse


def board(*rows):
    return json.dumps({"complete": True, "jobs": rows}).encode()


R = dict(
    id="x",
    title="Python　 开发 实习生",
    city="杭州",
    url="https://jobs.example.org/job/1?gh_src=feed&utm_source=foo&id=8",
    summary="接口\u200b   开发",
)


def test_stable_normalization_and_duplicate_collapse():
    data = parse("snapshot", board(R, R))
    assert list(data) == ["x"]
    row = data["x"]
    assert row.url == "https://jobs.example.org/job/1?id=8"
    assert row.title == "Python 开发 实习生" and row.summary == "接口 开发"
    assert (
        row
        == parse("snapshot", board({**R, "title": row.title, "updated": "ignore", "url": row.url}))["x"]
    )
    assert matches(dict(keywords="java,Python", city="杭州 上海"), row.data())
    assert not matches(dict(keywords="python", city="", exclude="实习"), row.data())


def test_greenhouse_content_and_reordered_departments():
    record = {
        "id": 72,
        "title": "Data Engineer",
        "location": {"name": "Singapore"},
        "absolute_url": R["url"],
        "content": "&lt;h2&gt;Team&lt;/h2&gt;&lt;p&gt;Data pipelines&lt;/p&gt;",
        "departments": [{"name": "Research"}, {"name": "Platform"}],
    }
    obj = {"jobs": [record], "meta": {"total": 1}}
    job = parse("greenhouse", json.dumps(obj).encode())["72"]
    assert job.summary == "Team Data pipelines" and job.department == "Platform / Research"
    obj["meta"]["total"] = 2
    with pytest.raises(InvalidFeed, match="partial_list"):
        parse("greenhouse", json.dumps(obj).encode())


def test_json_ld_graph():
    record = {
        "@type": "JobPosting",
        "identifier": {"value": "JD-17"},
        "title": "Backend intern",
        "url": R["url"],
        "jobLocation": [{"address": {"addressLocality": "广州"}}],
        "employmentType": ["INTERN"],
        "description": "<p>SQL</p>",
    }
    raw = (
        '<script type="application/ld+json">'
        + json.dumps({"@graph": [{"@type": "Organization"}, record]})
        + "</script>"
    )
    job = parse("jsonld", raw.encode())["JD-17"]
    assert (job.city, job.contract, job.summary) == ("广州", "INTERN", "SQL")


@pytest.mark.parametrize(
    "raw",
    [
        b"[]",
        b"not json",
        board(),
        board(R, {**R, "title": "other"}),
        board({**R, "url": "javascript:void(0)"}),
        board({**R, "url": "https://user@corp.example/path"}),
        board(R, {}),
        board({**R, "id": ""}),
        board({**R, "summary": "a" * 31000}),
    ],
)
def test_entire_observation_fails_closed(raw):
    with pytest.raises(InvalidFeed):
        parse("snapshot", raw)
