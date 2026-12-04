# library_docs: guides you write yourself

Markdown files here are added to the kiosk's search index alongside your website,
for things the website doesn't cover well. Each `##` section becomes one searchable
passage, so give each section a heading someone might search for, and make it make
sense on its own. See docs/ADAPTING.md for details.

The files here are Dominican University's, included as examples of the format:

- `database_access_guide.md`, `news_database_access.md`: how to get into databases, step by step
- `database_catalog.md`: databases grouped by subject
- `databases_supplement.md`: a special file; each `## Database Name` section with an
  `**Access:** URL` line adds detail to the matching entry from the website's A-Z list,
  or adds a database the list is missing

Replace them with your own, or delete them. After changing anything here, rebuild the
index (`python nightly_refresh.py --force-rebuild`, or wait for the nightly refresh).
