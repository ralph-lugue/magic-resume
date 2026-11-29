"""Sample resume data used to preview templates.

This stands in for the (future) tailored-resume output so a template can be
rendered and inspected before any real content exists. Bolded tech terms in the
summary and bullets are part of the content itself (emitted with `|safe`),
mirroring how the final tailored resume will arrive.
"""

SAMPLE_RESUME = {
    "name": "Jordan A. Rivera",
    "title": "Senior Backend Engineer",
    "contact": {
        "phone": "(415) 555-0142",
        "email": "jordan.rivera@example.com",
        "address": "San Francisco, CA",
        "linkedin": "linkedin.com/in/jordanrivera",
    },
    "summary": (
        "Backend engineer with 8+ years building distributed systems and "
        "<strong>event-driven</strong> services in <strong>Python</strong>. "
        "Deep experience with <strong>FastAPI</strong> and <strong>Django</strong> "
        "behind high-traffic APIs, <strong>PostgreSQL</strong> data modeling, and "
        "<strong>microservices</strong> deployed on <strong>AWS</strong> with "
        "<strong>Kubernetes</strong>. Comfortable owning a service end to end — "
        "schema, queue, deploy, and the on-call pager that comes with it."
    ),
    "skills": [
        {"group": "Languages", "entries": ["Python", "Go", "TypeScript", "SQL", "Bash"]},
        {"group": "Frameworks", "entries": ["FastAPI", "Django", "Flask", "Celery", "React"]},
        {"group": "Data", "entries": ["PostgreSQL", "Redis", "Kafka", "Elasticsearch", "TimescaleDB"]},
        {"group": "Cloud & Infra", "entries": ["AWS", "Kubernetes", "Docker", "Terraform", "GitHub Actions"]},
        {"group": "Practices", "entries": ["Microservices", "Event-driven architecture", "CI/CD", "Observability"]},
    ],
    "experience": [
        {
            "company": "Meridian Fleet Systems",
            "role": "Senior Backend Engineer",
            "location": "San Francisco, CA",
            "start": "2021",
            "end": "Present",
            "bullets": [
                "Rebuilt the vehicle telemetry ingestion path in <strong>Python</strong> and "
                "<strong>FastAPI</strong>, moving from synchronous writes to a "
                "<strong>Kafka</strong>-backed <strong>event-driven</strong> pipeline that now "
                "absorbs 40k messages/sec from a fleet of 12,000 vehicles with sub-second lag.",
                "Modeled time-series telemetry in <strong>TimescaleDB</strong> on top of "
                "<strong>PostgreSQL</strong>, cutting dashboard query latency from ~4s to under "
                "300ms for the operations team.",
                "Split a monolith into six <strong>microservices</strong> on "
                "<strong>Kubernetes</strong>, which let the team ship independently and dropped "
                "deploy-related incidents by roughly 60%.",
                "Owned the alerting service end to end — <strong>Redis</strong> streams for "
                "fan-out, <strong>Celery</strong> for scheduled checks — delivering fleet-health "
                "alerts to 800+ daily active dispatchers.",
                "Added structured logging and tracing across services, so a typical production "
                "investigation went from an afternoon to about fifteen minutes.",
                "Wrote the <strong>Terraform</strong> modules and <strong>GitHub Actions</strong> "
                "pipelines that the whole backend group now uses to provision and deploy on "
                "<strong>AWS</strong>.",
                "Mentored two junior engineers through their first on-call rotations and ran the "
                "weekly design review for the data platform.",
            ],
        },
        {
            "company": "Brightline Mobile",
            "role": "Backend Engineer",
            "location": "Oakland, CA",
            "start": "2018",
            "end": "2021",
            "bullets": [
                "Built and maintained the <strong>Django</strong> REST APIs powering the "
                "company's iOS and Android apps, serving around 250k monthly active users.",
                "Introduced <strong>Redis</strong> caching and query tuning on "
                "<strong>PostgreSQL</strong> that took the slowest app endpoints from 1.2s down "
                "to under 200ms at the 95th percentile.",
                "Designed the background job system on <strong>Celery</strong> for push "
                "notifications and nightly reconciliation, processing about 2M jobs a day.",
                "Containerized the services with <strong>Docker</strong> and moved staging and "
                "production onto <strong>AWS</strong>, replacing a hand-managed VM setup.",
                "Added a <strong>Go</strong> service for the high-throughput image-resize path "
                "after profiling showed it was the app's biggest latency offender.",
                "Partnered with the mobile team on API contracts and versioning so older app "
                "builds kept working through three major releases.",
            ],
        },
        {
            "company": "Cobalt Analytics",
            "role": "Software Engineer",
            "location": "Remote",
            "start": "2016",
            "end": "2018",
            "bullets": [
                "Wrote <strong>Python</strong> ETL jobs that pulled from a dozen third-party "
                "APIs into a central <strong>PostgreSQL</strong> warehouse for the analytics team.",
                "Built internal reporting endpoints in <strong>Flask</strong> that replaced a "
                "pile of manual spreadsheet exports.",
                "Set up the first <strong>CI/CD</strong> pipeline at the company, getting the "
                "team from manual deploys to automated test-and-ship in a few weeks.",
            ],
        },
    ],
    "education": [
        {
            "school": "University of California, Berkeley",
            "degree": "B.S. in Computer Science",
            "location": "Berkeley, CA",
            "year": "2016",
        },
    ],
}
