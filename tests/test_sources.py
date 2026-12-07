from radar.sources import ats, boards, email_alerts


def test_remotive():
    data = {
        "job-count": 1,
        "jobs": [
            {
                "id": 1,
                "url": "https://remotive.com/remote-jobs/data/x-1",
                "title": "Data Engineer",
                "company_name": "Acme",
                "category": "Data",
                "job_type": "contract",
                "publication_date": "2026-12-01T10:00:00",
                "candidate_required_location": "LATAM",
                "salary": "$50k - $70k",
                "description": "<p>Build <b>pipelines</b></p>",
            }
        ],
    }
    [job] = boards.parse_remotive(data)
    assert job.title == "Data Engineer" and job.company == "Acme"
    assert job.location == "LATAM"
    assert "Build pipelines" in job.description and "$50k" in job.description
    assert job.published_at.year == 2026


def test_remoteok_skips_legal_notice_and_reads_salary():
    data = [
        {"legal": "notice"},
        {
            "id": "9",
            "position": "Analytics Engineer",
            "company": "Beta",
            "url": "https://remoteok.com/remote-jobs/9",
            "location": "Worldwide",
            "salary_min": 60000,
            "salary_max": 84000,
            "date": "2026-12-02T00:00:00+00:00",
            "tags": ["dbt"],
        },
    ]
    [job] = boards.parse_remoteok(data)
    assert job.monthly_usd_range() == (5000, 7000)


def test_himalayas_worldwide_when_no_restrictions():
    data = {
        "jobs": [
            {
                "title": "Data Analyst",
                "companyName": "Gamma",
                "applicationLink": "https://himalayas.app/companies/gamma/jobs/data-analyst",
                "guid": "g-1",
                "locationRestrictions": [],
                "minSalary": 4000,
                "maxSalary": 5000,
                "salaryPeriod": "month",
                "currency": "USD",
                "pubDate": 1764547200,
                "description": "<p>SQL</p>",
            }
        ]
    }
    [job] = boards.parse_himalayas(data)
    assert job.location == "Worldwide"
    assert job.monthly_usd_range() == (4000, 5000)


def test_wwr_rss():
    xml = """<rss><channel><item>
      <title>Delta: Senior Data Engineer</title>
      <region>Anywhere in the World</region>
      <link>https://weworkremotely.com/remote-jobs/delta-senior-data-engineer</link>
      <guid>https://weworkremotely.com/remote-jobs/delta-senior-data-engineer</guid>
      <pubDate>Tue, 01 Dec 2026 12:00:00 +0000</pubDate>
      <description>&lt;p&gt;Python&lt;/p&gt;</description>
    </item></channel></rss>"""
    [job] = boards.parse_wwr(xml)
    assert (job.company, job.title) == ("Delta", "Senior Data Engineer")
    assert job.description == "Python"


def test_greenhouse_unescapes_content():
    data = {
        "jobs": [
            {
                "id": 5,
                "title": "Data Platform Engineer",
                "absolute_url": "https://job-boards.greenhouse.io/x/jobs/5",
                "location": {"name": "Remote, LATAM"},
                "updated_at": "2026-12-03T00:00:00-05:00",
                "content": "&lt;p&gt;We use &lt;strong&gt;Airflow&lt;/strong&gt;&lt;/p&gt;",
            }
        ]
    }
    [job] = ats.parse_greenhouse(data, "x")
    assert job.description == "We use Airflow"
    assert job.company == "x"


def test_lever_salary_and_workplace():
    data = [
        {
            "id": "abc",
            "text": "Automation Engineer",
            "hostedUrl": "https://jobs.lever.co/y/abc",
            "categories": {"location": "Brazil", "commitment": "Contract"},
            "workplaceType": "remote",
            "createdAt": 1764633600000,
            "descriptionPlain": "n8n and Python",
            "salaryRange": {
                "min": 3500, "max": 4500, "currency": "USD", "interval": "per-month-salary"
            },
        }
    ]
    [job] = ats.parse_lever(data, "y")
    assert job.location == "remote: Brazil"
    assert job.monthly_usd_range() == (3500, 4500)


def test_ashby_skips_unlisted_and_appends_compensation():
    data = {
        "jobs": [
            {"title": "Hidden", "isListed": False},
            {
                "id": "1",
                "title": "Data Engineer",
                "jobUrl": "https://jobs.ashbyhq.com/z/1",
                "workplaceType": "Remote",
                "location": "Americas",
                "descriptionPlain": "Python",
                "publishedAt": "2026-12-01T00:00:00Z",
                "compensation": {"scrapeableCompensationSalarySummary": "$90K - $110K"},
            },
        ]
    }
    [job] = ats.parse_ashby(data, "z")
    assert job.location == "Remote: Americas"
    assert "$90K" in job.description


LINKEDIN_ALERT = """
<html><head><style>.x{color:red}</style></head><body>
<a href="https://www.linkedin.com/comm/jobs/view/4100000001/?trackingId=abc">Data Engineer</a>
<p>Acme Corp · Brazil (Remote)</p>
<a href="https://www.linkedin.com/comm/jobs/view/4100000001/?trk=btn">View job</a>
<a href="https://www.linkedin.com/comm/jobs/view/4100000002/">Analytics Engineer</a>
<p>Beta · Latin America (Remote)</p>
<a href="https://www.linkedin.com/comm/jobs/alerts">Manage alerts</a>
</body></html>
"""


def test_linkedin_alert_email():
    jobs = email_alerts.parse_alert_html(LINKEDIN_ALERT, "linkedin")
    assert [j.title for j in jobs] == ["Data Engineer", "Analytics Engineer"]
    assert jobs[0].url == "https://www.linkedin.com/jobs/view/4100000001/"
    assert "Acme Corp" in jobs[0].description
    assert "Beta" in jobs[1].description and "Acme" not in jobs[1].description
    assert jobs[0].key != jobs[1].key


def test_indeed_alert_with_encoded_tracking_link():
    body = (
        '<a href="https://cts.indeed.com/v3/abc?u=https%3A%2F%2Fbr.indeed.com%2Frc%2Fclk'
        '%3Fjk%3D0123456789abcdef%26from%3Dja">Analista de Dados Pleno</a><span>Empresa X</span>'
    )
    [job] = email_alerts.parse_alert_html(body, "indeed")
    assert job.source_id == "0123456789abcdef"
    assert job.url == "https://www.indeed.com/viewjob?jk=0123456789abcdef"


def test_wellfound_alert():
    body = '<a href="https://wellfound.com/jobs/3456789-ai-engineer">AI Engineer</a>'
    [job] = email_alerts.parse_alert_html(body, "wellfound")
    assert job.url == "https://wellfound.com/jobs/3456789"
