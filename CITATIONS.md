# Citations and upstream sources

This repository adapts four pieces from
[ethical-genealogy-agent-kit](https://github.com/starl3xx/ethical-genealogy-agent-kit)
(MIT, Copyright (c) 2026 starl3xx), commit
`c666fed72ecbee58af05011a7f2ddad860cf9dae` (29 December 2026, plugin version 1.0.45).

The original MIT notice is in
[`licenses/ethical-genealogy-agent-kit/LICENSE`](licenses/ethical-genealogy-agent-kit/LICENSE).

## What was adapted

| Piece | Upstream path | Here |
| --- | --- | --- |
| Archive search links | `skills/genealogy-search-links/` | `skills/genealogy-search-links/` |
| Library of Congress access | `skills/library-of-congress-ethical-access/` | `skills/library-of-congress-ethical-access/` |
| NARA, GovInfo, NYPL, Europeana | `tools/archive_apis.py`, `tools/refusals.py` | `tools/archive_apis.py`, `tools/refusals.py` |
| Evidence checks | `tools/claims.py`, `tools/same_person.py` | `tools/claims.py`, `tools/same_person.py` |
| Family tree checks | `skills/family-tree-file/`, `tools/tree_file.py`, `tools/living.py` | same names, plus the vendored program below |

## Third-party material carried with those pieces

- **flip-genealogy** (Marc Lavallee, MIT): the archive register in
  `skills/genealogy-search-links/scripts/archives.json` keeps the access rules
  and control searches of 114 archives, in their own words, from commit
  `140fde13`
  ([source](https://github.com/lavallee/flip-genealogy/tree/140fde139c7e2de7c70f1468a430cf06dd0e7f45/flipgen/data/archives)).
  The MIT notice is in [`licenses/flip-genealogy/LICENSE`](licenses/flip-genealogy/LICENSE).
- **open-genealogy-kit** (ParaProServices, MIT): the program behind
  `tools/tree_file.py`, vendored at commit
  `2332af613c5d42ed54a4a040f19c84c22c2e95ef` in `tools/open-genealogy-kit/`.
  Its licence and third-party notices are in that folder and in
  [`licenses/open-genealogy-kit/`](licenses/open-genealogy-kit/).
- **How the links of newspaper sites are built:** the kit learned many forms
  from the public code of
  [`tajchert/genealogy-research`](https://github.com/tajchert/genealogy-research) (MIT),
  [`Tiberriver256/kinloom`](https://github.com/Tiberriver256/kinloom) (MIT),
  [`richardwooding/kin`](https://github.com/richardwooding/kin) (MIT),
  [Gallicagram](https://github.com/regicid/docker_gallicagram),
  the [GLAM Workbench](https://glam-workbench.net/) of Tim Sherratt, and
  [ezPAARSE](https://github.com/ezpaarse-project/ezpaarse-platforms).
  The builders themselves are the kit's own.
- **Claims, people and living-person rules:** the kit wrote `claims.py`,
  `same_person.py`, `living.py` and `refusals.py` from scratch, after the
  projects named in the kit's own `CITATIONS.md`.

## Left out

The kit's multi-agent coordinator, human desk, setup app and UI charts are not
in this repository. Commands that used to call those pieces now stand alone.
