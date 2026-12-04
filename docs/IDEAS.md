# Future directions and other uses

The kiosk is one use of a general pattern: **a local AI that answers questions only
from a collection of trusted documents, cites its sources, and says when it doesn't
know.** It runs on one Mac mini or GPU server with no outside AI service, so content
and questions stay on campus. This page collects ideas for growing the library
kiosk and for using the same system elsewhere. None of these is built yet. Each
section says what it would take.

---

## Upgrades to the library kiosk

### Language and access

- **Spanish on the kiosk screen.** The answering engine already answers in Spanish (92% of
  Spanish test questions found the right page, the same as English). What remains is an
  English/Español switch on the screen, translated buttons, and review by native speakers.
- **Voice.** Speak a question and hear the answer. Both can run locally: speech-to-text
  with Whisper (whisper.cpp runs well on Apple Silicon), and text-to-speech with Piper or
  the voices built into macOS. This helps people with low vision or limited literacy,
  and anyone who would rather talk than type.
- **Accessibility review.** Large-text mode, screen-reader testing, high contrast, and a
  WCAG 2.1 AA audit of the kiosk page.
- **More languages.** Polish, Arabic, Chinese or whatever your community speaks. Each needs
  a translated test set and a fluent reviewer; see [ADAPTING.md](ADAPTING.md#other-languages).

### Live information

Today the kiosk knows what the website said last night. Library systems have APIs
that could answer live questions:

- **Catalog:** "Do you have *Beloved*? Is it checked out?" (Alma/Primo, Sierra, Koha,
  or WorldCat APIs)
- **Room booking:** "Is a study room free at 3?" (LibCal API)
- **Live librarian handoff:** when the kiosk can't answer, offer to open a LibAnswers chat
  or text conversation with the question already filled in.

These would be added as *tools* the AI can call, alongside the search it already does.
Live results should be shown as they come back from the system, not reworded by the AI,
so availability and times are never garbled.

### Learning from use

- **Thumbs up/down on each answer**, stored with the question, so staff can review the
  answers people found unhelpful.
- **A weekly email to staff** listing the most-asked questions the kiosk couldn't answer.
  These are gaps to fill in `library_docs/` or on the website.
- **Grow the test set from real questions.** Add each question the kiosk got wrong to
  `eval/eval_set.jsonl` with its correct page, so the nightly test catches it from then on.

### On the website, not just in the building

- **A chat bubble on the library website** that opens the kiosk in a small window
  (an `<iframe>`), or a QR code on study-room doors and printers.
- **Bigger model, more people at once.** A Mac mini answers one question at a time in
  about 5 seconds, enough for a kiosk and light website use. For heavier use, a GPU server
  can run a larger, more capable model and answer several people at once. Test it under
  load before announcing it widely.

---

## A robot greeter

A robot in the library lobby or at orientation could use the kiosk's answering engine
as its knowledge. The work is mostly at the edges:

```
 person speaks ──► speech-to-text ──► answering engine (this repository) ──► answer text
                     (on the robot or                                            │
                      the Mac mini)                                              ▼
 robot speaks, gestures, ◄──────────────────────────────── text-to-speech + short spoken version
 shows the source link or a QR code on its screen
```

What it would take:

1. **An API.** Today the engine is reached through the kiosk web page. A small web
   API (for example, FastAPI) around `stream_query()` would let a robot, a phone app, or
   another web page ask questions. This is the main software change, and most of the other
   ideas on this page need it too.
2. **Spoken answers.** Written answers include links and bullet lists. A robot needs a
   shorter, spoken version, plus a QR code or screen to hand over the link. A second
   answer style in the instructions can produce one.
3. **Wayfinding.** "Where are the 3D printers?" is the most natural robot question. A
   short `library_docs/` guide with each service's floor and directions makes answers
   consistent. A robot that can move could map each place to a point on the floor plan.
4. **Choosing a robot.** Social and telepresence robots with a speech SDK and a screen
   (for example, Misty, Furhat, Pepper or Temi) or a custom build (a Raspberry Pi or
   Jetson on a mobile base) can all call an API. Check the vendor's SDK for an HTTP client
   and whether speech recognition runs on the robot or in their cloud. Local speech
   keeps the no-cloud privacy promise.

A robot draws attention, and people will test it, so the "I don't know, here's a
librarian" behaviour matters even more. Plan for noise, for children, and for silly
questions.

---

## Other uses for the same system

Everything below reuses the same pipeline: read the content, build the index, test it,
refresh it nightly, answer with citations, refuse what isn't covered. Each needs its own
`institution.json`-style settings, content source, test questions and refusal message.

| Use | Content | Who it helps | Watch out for |
|---|---|---|---|
| **Course assistant** | Syllabi, course schedules, assignment instructions, course policies (from the LMS: Canvas, Moodle, Brightspace) | Students: "When is the lit review due?", "What's the late policy?" | Instructors must agree and own the content; answer logistics, not homework; never index grades or student work (FERPA) |
| **Admissions and financial aid** | Requirements, deadlines, costs, scholarships, FAFSA steps, campus-visit info | Prospective students and families, in English and Spanish. A strong fit for an HSI, where many parents prefer Spanish | Deadlines and dollar amounts must be current (nightly refresh, show the date); always refer to a counselor; never anything about an individual application |
| **Student services desk** | Student handbook, academic catalog, registrar, advising, IT help (Wi-Fi, passwords, software) | Students at any hour | Policies differ by program and year; cite the catalog year |
| **Faculty and staff handbook** | HR policies, benefits, faculty handbook, IRB and grant procedures, purchasing | Employees | Not public. Needs a login (see below) |
| **Archives and special collections** | Finding aids, collection guides, digitized-collection descriptions | Researchers and genealogists | Long, structured documents; may need different chunking |
| **Campus wayfinding kiosk** | Buildings, offices, hours, events | Visitors and new students in the student center | Room and office changes each term |
| **Public libraries** | Library services plus community resources: ESL classes, citizenship, tax help, social services | Patrons, in their languages | Referral information must be current; refer to staff for anything sensitive |
| **K-12, museums, local government** | Handbooks, exhibits, service guides | Families, visitors, residents | Each needs its own refusal message and test set |

### What changes for these uses

- **Several collections on one server.** Each use gets its own index and settings; a
  small router (or a separate kiosk page per use) picks the index. The Mac mini can hold
  several indexes; they are small (tens of MB) compared with the models.
- **Logins for non-public content.** The kiosk is open to anyone and should only ever hold
  public content. Course materials, handbooks and anything internal need sign-in through
  campus single sign-on (SAML or OIDC, often via a proxy in front of the app) and
  per-person access rules. Keep internal content in a separate index from public content.
- **Other content sources.** LMS and document-system APIs, PDFs (syllabi are often PDFs;
  add a PDF reader to the crawl step), and shared drives. Keep a record of where each
  passage came from, so citations still work.
- **A test set for each use.** The 92% figure is for library questions. Each new use
  needs its own real questions and pages before anyone relies on it.

---

## Principles to keep

Whatever it grows into, these are why people can trust it:

1. **Answer only from the collection, and cite it.** No answer without a source people can check.
2. **Refuse and refer.** "I don't know, but here's who does" beats a confident guess.
3. **Say it's AI.** Make clear on screen that answers are AI-written and may be wrong.
4. **Keep it current, and test before switching.** Stale deadlines do real harm; the
   nightly test-before-switch habit should carry over to every use.
5. **Keep it local and minimal.** Store only what you need to improve the service, never
   who asked, and set a retention period ([OPERATIONS.md](OPERATIONS.md#privacy)).
6. **Have people check it.** Subject experts review answers in their area, and fluent
   speakers review each language.
