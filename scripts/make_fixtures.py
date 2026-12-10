"""Write the synthetic test documents in fixtures/ (tracked; no real person).

    python scripts/make_fixtures.py        # project venv (python-docx)

Writes:
  resume_overflow.docx   one page as uploaded; the fake LLM's tailoring
                         lengthens it past one page, so page fitting runs
  parsee_resume.docx     the ParseeResume of a Parsee session: the same
                         entries plus an extra job and extra bullets
  resume.tex, resume.txt the same resume in the other two formats
  cover_letter.docx      letter with a requirement table (3 rows)
  posting.txt            long posting with pay/benefits/EEO text (declutter runs)
  acc.md                 Additional Candidate Context (contains the phone
                         number once, so the ACC scrub has work to do)
  seed.json              the sessions and placeholders scripts/sandbox.py seeds

Every name, address, phone number and employer here is made up.
"""

from __future__ import annotations

import json
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.shared import Pt, Inches

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "fixtures"

NAME = "Jordan Avery"
CITY = "Springfield, OH"
PHONE = "(555) 010-0142"
EMAIL = "jordan.avery@example.com"
LINKEDIN = "linkedin.com/in/jordan-avery-example"

SUMMARY = ("Backend engineer with seven years of experience building reliable services, data "
           "pipelines and internal tools for logistics and healthcare teams.")
SKILLS_LANG = "Python, TypeScript, SQL, Go, Bash"
SKILLS_TOOLS = "PostgreSQL, Redis, Kafka, Docker, Kubernetes, AWS, Terraform, GitHub Actions"

JOBS = [
    ("Senior Software Engineer | Northwind Logistics | 2022 - Present", "job1", [
        "Led the redesign of the shipment tracking service in Python and PostgreSQL, cutting p95 "
        "API latency from 900 ms to 180 ms for 40 internal and partner integrations.",
        "Built a Kafka event pipeline that replaced nightly batch jobs, giving dispatchers "
        "real-time delivery status and removing about 30 manual status checks per day.",
        "Introduced contract tests and staged rollouts in GitHub Actions, reducing production "
        "incidents caused by deployments by roughly half over two quarters.",
        "Mentored three engineers through design reviews and pairing, and wrote the team's "
        "on-call runbook used during weekly incident rotations.",
    ]),
    ("Software Engineer | Contoso Health | 2019 - 2021", "job2", [
        "Developed HIPAA-compliant REST APIs in Go for appointment scheduling used by 120 "
        "clinics, with audit logging and role-based access control.",
        "Migrated a legacy cron-based reporting system to containerized jobs on Kubernetes, "
        "making monthly compliance reports reproducible and cutting runtime from 6 hours to 40 minutes.",
        "Partnered with product and clinical staff to define data models for patient intake, "
        "reducing duplicate records through validation rules at the API boundary.",
        "Automated infrastructure provisioning with Terraform modules for staging and "
        "production, replacing hand-built environments.",
    ]),
    ("Junior Developer | Fabrikam Studios | 2017 - 2019", "job3", [
        "Maintained TypeScript and Node.js services behind the studio's asset management "
        "portal, fixing performance issues in file upload and search.",
        "Wrote SQL reports and Bash tooling that helped producers track asset review status "
        "across five concurrent projects.",
        "Added end-to-end tests for the upload workflow, catching regressions before weekly "
        "releases to artists and producers.",
    ]),
]
PROJECT = ("Route Planner (open source) | github.com/route-planner-demo/route-planner", "proj1", [
    "Built a route optimization service in Python using OR-Tools that plans multi-stop "
    "deliveries for small fleets, with a REST API and a React map view.",
    "Packaged it with Docker Compose and documented deployment, and it is used by two local "
    "courier businesses for daily routing.",
])
EDUCATION = "B.S. Computer Science | Ohio State University | 2017"

# ParseeResume extras (Parsee-only placeholders).
PARSEE_EXTRA_JOB1 = ("Ran quarterly reliability reviews with operations leads, turning incident "
                     "findings into a prioritized backlog of platform fixes.")
PARSEE_TA = ("Teaching Assistant | Ohio State University | 2016 - 2017", "ta", [
    "Led weekly lab sections for an introductory data structures course of 60 students.",
    "Built autograder scripts in Python that gave students feedback on assignments within minutes.",
])
PARSEE_CERT = "Certifications: AWS Certified Developer - Associate (2023)"


def _base_doc() -> Document:
    doc = Document()
    sec = doc.sections[0]
    sec.top_margin = sec.bottom_margin = Inches(0.6)
    sec.left_margin = sec.right_margin = Inches(0.7)
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10.5)
    style.paragraph_format.space_after = Pt(1)
    return doc


def _heading(doc: Document, text: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(6)
    run = p.add_run(text)
    run.bold = True
    run.font.size = Pt(11.5)


def _bullet(doc: Document, text: str) -> None:
    p = doc.add_paragraph(text, style="List Bullet")
    p.paragraph_format.space_after = Pt(1)


def _resume_doc(parsee: bool = False) -> Document:
    doc = _base_doc()
    p = doc.add_paragraph()
    r = p.add_run(NAME)
    r.bold = True
    r.font.size = Pt(16)
    doc.add_paragraph(f"{CITY} | {PHONE} | {EMAIL} | {LINKEDIN}")
    _heading(doc, "SUMMARY")
    doc.add_paragraph(SUMMARY)
    _heading(doc, "SKILLS")
    doc.add_paragraph(f"Languages: {SKILLS_LANG}")
    doc.add_paragraph(f"Tools: {SKILLS_TOOLS}")
    _heading(doc, "EXPERIENCE")
    for title, _, bullets in JOBS:
        doc.add_paragraph().add_run(title).bold = True
        for b in bullets:
            _bullet(doc, b)
        if parsee and title.startswith("Senior"):
            _bullet(doc, PARSEE_EXTRA_JOB1)
    if parsee:
        doc.add_paragraph().add_run(PARSEE_TA[0]).bold = True
        for b in PARSEE_TA[2]:
            _bullet(doc, b)
    _heading(doc, "PROJECTS")
    doc.add_paragraph().add_run(PROJECT[0]).bold = True
    for b in PROJECT[2]:
        _bullet(doc, b)
    _heading(doc, "EDUCATION")
    doc.add_paragraph(EDUCATION)
    if parsee:
        doc.add_paragraph(PARSEE_CERT)
    return doc


def _resume_placeholders(*, tex: bool = False) -> list[dict]:
    phs = [
        {"key": "name_0", "type": "sensitive", "text": NAME},
        {"key": "phone_0", "type": "sensitive", "text": PHONE},
        {"key": "email_0", "type": "sensitive", "text": EMAIL},
        {"key": "linkedin_url", "type": "sensitive", "text": LINKEDIN},
        {"key": "summary", "type": "tailor", "text": SUMMARY},
        {"key": "skills_languages", "type": "tailor", "text": SKILLS_LANG},
        {"key": "skills_tools", "type": "tailor", "text": SKILLS_TOOLS},
        {"key": "job1_role", "type": "tailor", "text": "Senior Software Engineer"},
    ]
    for _, prefix, bullets in JOBS + [PROJECT]:
        for i, b in enumerate(bullets, start=1):
            phs.append({"key": f"{prefix}_b{i}", "type": "tailor", "text": _tex_escape(b) if tex else b})
    return phs


def _tex_escape(s: str) -> str:
    return s.replace("%", r"\%").replace("&", r"\&").replace("#", r"\#")


TEX_PREAMBLE = r"""\documentclass[10pt]{article}
\usepackage[margin=0.6in]{geometry}
\usepackage{enumitem}
\pagestyle{empty}
\setlength{\parindent}{0pt}
\newcommand{\resumeItem}[1]{\item\small{#1}}
\newcommand{\resumeItemListStart}{\begin{itemize}[leftmargin=0.15in,itemsep=1pt,topsep=1pt]}
\newcommand{\resumeItemListEnd}{\end{itemize}}
\newcommand{\resumeSection}[1]{\vspace{4pt}\textbf{\large #1}\par\hrule\vspace{2pt}}
"""


def _tex() -> str:
    lines = [TEX_PREAMBLE, r"\begin{document}", "",
             r"\begin{center}",
             r"{\LARGE \textbf{" + NAME + r"}}\\",
             f"{CITY} $|$ {PHONE} $|$ {EMAIL} $|$ {LINKEDIN}",
             r"\end{center}", "",
             r"\resumeSection{Summary}", SUMMARY, "",
             r"\resumeSection{Skills}",
             r"\textbf{Languages:} " + SKILLS_LANG + r"\\",
             r"\textbf{Tools:} " + SKILLS_TOOLS, ""]
    lines.append(r"\resumeSection{Experience}")
    for title, _, bullets in JOBS:
        lines.append(r"\textbf{" + title.replace("|", r"$|$") + "}")
        lines.append(r"\resumeItemListStart")
        lines += [r"  \resumeItem{" + _tex_escape(b) + "}" for b in bullets]
        lines.append(r"\resumeItemListEnd")
    lines.append(r"\resumeSection{Projects}")
    lines.append(r"\textbf{" + PROJECT[0].replace("|", r"$|$") + "}")
    lines.append(r"\resumeItemListStart")
    lines += [r"  \resumeItem{" + _tex_escape(b) + "}" for b in PROJECT[2]]
    lines.append(r"\resumeItemListEnd")
    lines += [r"\resumeSection{Education}", EDUCATION.replace("|", r"$|$"), "", r"\end{document}", ""]
    return "\n".join(lines)


def _txt() -> str:
    lines = [NAME, f"{CITY} | {PHONE} | {EMAIL} | {LINKEDIN}", "", "SUMMARY", SUMMARY, "",
             "SKILLS", f"Languages: {SKILLS_LANG}", f"Tools: {SKILLS_TOOLS}", "", "EXPERIENCE"]
    for title, _, bullets in JOBS:
        lines.append(title)
        lines += [f"* {b}" for b in bullets]
        lines.append("")
    lines += ["PROJECTS", PROJECT[0]] + [f"* {b}" for b in PROJECT[2]]
    lines += ["", "EDUCATION", EDUCATION, ""]
    return "\n".join(lines)


CL_DATE = "December 10, 2026"
CL_OPENING = ("I am applying for the Senior Backend Engineer role at Acme Freight Systems. I have "
              "spent the last seven years building backend services for logistics and healthcare teams.")
CL_CLOSING = ("I would welcome the chance to talk about how my experience with event-driven "
              "systems could help your platform team. Thank you for your time.")
CL_ROWS = [
    ("Production experience with Python services", "Seven years building and running Python APIs"),
    ("Event streaming with Kafka", "Replaced nightly batch jobs with a Kafka pipeline"),
    ("Cloud infrastructure as code", "Wrote Terraform modules for staging and production"),
]


def _cover_letter() -> tuple[Document, list[dict]]:
    doc = _base_doc()
    doc.add_paragraph(NAME)
    doc.add_paragraph(CL_DATE)
    doc.add_paragraph("Dear Hiring Manager,")
    doc.add_paragraph(CL_OPENING)
    table = doc.add_table(rows=1 + len(CL_ROWS), cols=2)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.cell(0, 0).text = "What you need"
    table.cell(0, 1).text = "What I bring"
    for i, (req, evi) in enumerate(CL_ROWS, start=1):
        table.cell(i, 0).text = req
        table.cell(i, 1).text = evi
    doc.add_paragraph(CL_CLOSING)
    doc.add_paragraph("Sincerely,")
    doc.add_paragraph(NAME)
    phs = [
        {"key": "name_0", "type": "sensitive", "text": NAME, "occurrence": 1},
        {"key": "date_0", "type": "sensitive", "text": CL_DATE},
        {"key": "cl_opening", "type": "tailor", "text": CL_OPENING},
        {"key": "cl_closing", "type": "tailor", "text": CL_CLOSING},
        {"key": "name_1", "type": "sensitive", "text": NAME, "occurrence": 2},
    ]
    for i, (req, evi) in enumerate(CL_ROWS, start=1):
        phs.append({"key": f"req_{i}", "type": "tailor", "text": req})
        phs.append({"key": f"evi_{i}", "type": "tailor", "text": evi})
    return doc, phs


POSTING = """Senior Backend Engineer

About Acme Freight Systems
Acme Freight Systems builds the software that mid-size carriers use to plan, dispatch and track
freight across North America. Our platform team owns the services behind real-time shipment
visibility, carrier integrations and billing. We are a remote-first team of 40 engineers.

What you will do
- Design, build and operate Python services that process millions of shipment events per day.
- Own event streaming infrastructure built on Kafka and PostgreSQL.
- Improve reliability through observability, staged rollouts and clear incident practices.
- Work with product managers and operations leads to turn customer problems into technical plans.
- Mentor engineers through code review, design review and pairing.

What we are looking for
- 5+ years building backend services in Python or Go.
- Experience with Kafka or a similar event streaming platform.
- Strong SQL and PostgreSQL skills, including schema design and query tuning.
- Experience running services on Kubernetes in AWS, with infrastructure as code (Terraform).
- Comfort owning services in production, including on-call.

Nice to have
- Logistics, supply chain or transportation domain experience.
- Experience with route optimization or geospatial data.

Compensation and benefits
The salary range for this role is $150,000 - $185,000 per year plus equity. We offer medical,
dental and vision insurance, a 401(k) match, 20 days of vacation and a home office stipend.

Equal opportunity
Acme Freight Systems is an equal opportunity employer. We welcome applicants of all
backgrounds and do not discriminate on the basis of race, religion, gender, sexual orientation,
age, disability or veteran status. If you need an accommodation during the hiring process,
please contact our recruiting team.

How to apply
Submit your resume through our careers page. Only shortlisted candidates will be contacted.
"""

ACC = f"""# Additional Candidate Context (synthetic test data)

- At Northwind Logistics I also built a Grafana dashboard for shipment event lag and set
  alerting thresholds with the operations team. Call me at {PHONE} for references.
- The Kafka pipeline handled about 2 million events per day at peak.
- I have used Go in production for two years (Contoso Health) and Python for seven.
- Route Planner started as a weekend project; it uses OR-Tools and PostGIS.
- I am thinner on frontend work: React only for small internal tools.
"""


def main() -> None:
    OUT.mkdir(exist_ok=True)
    _resume_doc().save(OUT / "resume_overflow.docx")
    _resume_doc(parsee=True).save(OUT / "parsee_resume.docx")
    (OUT / "resume.tex").write_text(_tex(), encoding="utf-8")
    (OUT / "resume.txt").write_text(_txt(), encoding="utf-8")
    cl_doc, cl_phs = _cover_letter()
    cl_doc.save(OUT / "cover_letter.docx")
    (OUT / "posting.txt").write_text(POSTING, encoding="utf-8")
    (OUT / "acc.md").write_text(ACC, encoding="utf-8")

    resume_phs = _resume_placeholders()
    parsee_phs = resume_phs + [
        {"key": "job1_b5", "type": "tailor", "text": PARSEE_EXTRA_JOB1},
        {"key": "ta_b1", "type": "tailor", "text": PARSEE_TA[2][0]},
        {"key": "ta_b2", "type": "tailor", "text": PARSEE_TA[2][1]},
    ]
    seed = {
        "_comment": "Read by scripts/sandbox.py seed. 'occurrence' picks the n-th match (default 1).",
        "posting": "posting.txt",
        "sessions": [
            {"name": "Sandbox DOCX (overflows after tailoring)", "file": "resume_overflow.docx",
             "acc": "acc.md", "placeholders": resume_phs,
             "cover_letter": {"file": "cover_letter.docx", "placeholders": cl_phs}},
            {"name": "Sandbox TeX", "file": "resume.tex", "acc": "acc.md",
             "placeholders": _resume_placeholders(tex=True)},
            {"name": "Sandbox TXT", "file": "resume.txt", "acc": "acc.md",
             "placeholders": _resume_placeholders()},
            {"name": "Sandbox Parsee pair", "file": "resume_overflow.docx",
             "parsee_file": "parsee_resume.docx", "acc": "acc.md",
             "placeholders": resume_phs, "parsee_placeholders": parsee_phs},
        ],
    }
    (OUT / "seed.json").write_text(json.dumps(seed, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote fixtures to {OUT}")


if __name__ == "__main__":
    main()
