"""The built-in, target-adhering resume layout.

New templates are seeded with this HTML body and CSS. The HTML is itself a
Jinja template rendered against a `resume` dict (see app.sample_data for the
shape). It is deliberately:

  * single column and ATS-friendly (real selectable text, no text-in-images),
  * sectioned exactly as the target: header (name / title / contact),
    Summary, Technical Skills, Experience, Education,
  * styled for a clean, professional 2-3 page document.

Bolded tech terms in Summary and Experience come from the data itself (the
content is emitted with `|safe`, so `<strong>…</strong>` in summary/bullets is
preserved). The Technical Skills list is intentionally not bolded.
"""

DEFAULT_HTML = """\
<article class="resume">
  <header class="head">
    <h1 class="name" data-f="name">{{ resume.name }}</h1>
    {% if resume.title %}<div class="title" data-f="title">{{ resume.title }}</div>{% endif %}
    <div class="contact">
      {%- set fields = [('phone', resume.contact.phone), ('email', resume.contact.email), ('address', resume.contact.address), ('linkedin', resume.contact.linkedin)] -%}
      {%- set ns = namespace(first=true) -%}
      {%- for k, v in fields if v -%}
        {%- if not ns.first %} &bull; {% endif -%}
        <span data-f="contact.{{ k }}">{{ v }}</span>
        {%- set ns.first = false -%}
      {%- endfor -%}
    </div>
  </header>

  {% if resume.summary %}
  <section class="block">
    <h2 class="section">Summary</h2>
    <p class="summary" data-f="summary">{{ resume.summary | safe }}</p>
  </section>
  {% endif %}

  {% if resume.skills %}
  <section class="block">
    <h2 class="section">Technical Skills</h2>
    <table class="skills" data-skills>
      {% for group in resume.skills %}
      <tr data-skill>
        <td class="skill-label" data-k="group">{{ group.group }}</td>
        <td class="skill-items" data-k="entries">{{ group.entries | join(', ') }}</td>
      </tr>
      {% endfor %}
    </table>
  </section>
  {% endif %}

  {% if resume.experience %}
  <section class="block">
    <h2 class="section">Experience</h2>
    <div data-exps>
    {% for job in resume.experience %}
    <div class="job" data-exp>
      <div class="job-head">
        <div class="job-left">
          <span class="company" data-k="company">{{ job.company }}</span>
          {% if job.role %} - <span class="role" data-k="role">{{ job.role }}</span>{% endif %}
        </div>
        <div class="job-right">
          {% if job.location %}<span class="loc" data-k="location">{{ job.location }}</span> {% endif %}
          {% if job.start or job.end %}<span class="dates"><span data-k="start">{{ job.start }}</span> - <span data-k="end">{{ job.end }}</span></span>{% endif %}
        </div>
      </div>
      <ul class="bullets" data-bullets>
        {% for b in job.bullets %}<li>{{ b | safe }}</li>{% endfor %}
      </ul>
    </div>
    {% endfor %}
    </div>
  </section>
  {% endif %}

  {% if resume.education %}
  <section class="block">
    <h2 class="section">Education</h2>
    <div data-edus>
    {% for ed in resume.education %}
    <div class="edu" data-edu>
      <div class="edu-left">
        <span class="school" data-k="school">{{ ed.school }}</span>
        {% if ed.degree %} - <span class="degree" data-k="degree">{{ ed.degree }}</span>{% endif %}
      </div>
      <div class="edu-right">
        {% if ed.location %}<span class="loc" data-k="location">{{ ed.location }}</span> {% endif %}
        {% if ed.year %}<span class="dates" data-k="year">{{ ed.year }}</span>{% endif %}
      </div>
    </div>
    {% endfor %}
    </div>
  </section>
  {% endif %}
</article>
"""

DEFAULT_CSS = """\
@page {
  size: Letter;
  margin: 0.6in 0.7in;
}

* { box-sizing: border-box; }

body {
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 10.5pt;
  line-height: 1.34;
  color: #1a1a1a;
}

.resume { width: 100%; }

/* Header */
.head { margin-bottom: 10pt; }
.name {
  font-size: 22pt;
  font-weight: 700;
  letter-spacing: 0.3pt;
  margin: 0;
}
.title {
  font-size: 11.5pt;
  color: #333;
  margin-top: 2pt;
  font-weight: 600;
}
.contact {
  font-size: 9.5pt;
  color: #444;
  margin-top: 5pt;
}

/* Sections */
.block { margin-top: 12pt; }
.section {
  font-size: 11pt;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.8pt;
  color: #111;
  border-bottom: 1.2pt solid #222;
  padding-bottom: 2pt;
  margin: 0 0 6pt 0;
}

.summary { margin: 0; text-align: justify; }
.summary strong, .bullets strong { font-weight: 700; color: #000; }

/* Skills */
.skills { width: 100%; border-collapse: collapse; }
.skills td { vertical-align: top; padding: 1.5pt 0; }
.skill-label {
  width: 1.55in;
  font-weight: 700;
  padding-right: 8pt;
  color: #111;
}
.skill-items { color: #222; }

/* Experience */
.job { margin-bottom: 9pt; }
.job:last-child { margin-bottom: 0; }
.job-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin-bottom: 2pt;
}
.company { font-weight: 700; font-size: 10.8pt; }
.role { font-weight: 600; color: #333; }
.job-right { text-align: right; white-space: nowrap; font-size: 9.5pt; color: #444; }
.job-right .loc { margin-right: 8pt; }
.dates { font-style: italic; }

.bullets { margin: 2pt 0 0 0; padding-left: 15pt; }
.bullets li { margin-bottom: 2.5pt; text-align: justify; }

/* Education */
.edu {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin-bottom: 3pt;
}
.school { font-weight: 700; }
.degree { color: #333; }
.edu-right { text-align: right; font-size: 9.5pt; color: #444; }
.edu-right .loc { margin-right: 8pt; }
"""

# A simple, professional cover-letter layout. Rendered via the same
# render_pdf/render_html helpers as resumes — the Jinja variable is still
# named `resume` (fixed by pdf.render_html), holding the letter's own fields
# instead of a resume schema: name, contact, date_str, company, paragraphs.
COVER_LETTER_HTML = """\
<article class="letter">
  <header class="lhead">
    <div class="lname">{{ resume.name }}</div>
    <div class="lcontact">{{ [resume.contact.phone, resume.contact.email, resume.contact.address, resume.contact.linkedin] | select | join('  |  ') }}</div>
  </header>
  <div class="ldate">{{ resume.date_str }}</div>
  {% if resume.company %}<div class="lcompany">{{ resume.company }}</div>{% endif %}
  <div class="lgreeting">Dear Hiring Manager,</div>
  {% for p in resume.paragraphs %}<p class="lpara">{{ p }}</p>{% endfor %}
  <div class="lclose">Sincerely,<br>{{ resume.name }}</div>
</article>
"""

COVER_LETTER_CSS = """\
@page {
  size: Letter;
  margin: 0.9in 1in;
}

* { box-sizing: border-box; }

body {
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 11pt;
  line-height: 1.5;
  color: #1a1a1a;
}

.letter { width: 100%; }

.lname { font-size: 16pt; font-weight: 700; }
.lcontact { font-size: 9.5pt; color: #444; margin-top: 3pt; }
.ldate { margin-top: 20pt; }
.lcompany { margin-top: 4pt; }
.lgreeting { margin-top: 20pt; }
.lpara { margin-top: 14pt; text-align: justify; }
.lclose { margin-top: 20pt; }
"""
