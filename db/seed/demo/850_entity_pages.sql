-- Demo data set, part 9 (task 3429): three wiki pages (db/seed/demo/wiki/) and what they are about, written the way the
-- page loader writes them.
SELECT entity_pages_replace($$[
  {"path": "guides/backups.md", "title": "Backups", "status": "current",
   "projects": ["demo-ops"], "about": ["host:demo-nfs-01", "service:nightly-copy"]},
  {"path": "guides/build-machine.md", "title": "Build machine", "status": "current",
   "projects": ["demo-ops"], "about": ["host:demo-compute-01", "agent:alpha"]},
  {"path": "weather/station.md", "title": "Station", "status": "current",
   "projects": [], "about": ["host:demo-gpu-01"]}
]$$::jsonb);
