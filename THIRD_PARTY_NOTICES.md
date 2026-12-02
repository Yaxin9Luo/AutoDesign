# Third-Party Notices

AutoDesign is licensed under the MIT License, except for the third-party
components and assets listed below. Each third-party item remains subject to
its own license terms.

## Bundled in this repository

### KaTeX

- Files: `assets/vendor/katex/`
- Copyright: Copyright 2013-2020 Khan Academy and other contributors
- Upstream: https://github.com/KaTeX/KaTeX
- License: MIT
- License text: `assets/vendor/katex/LICENSE`

### html-ppt-skill-derived references

- Files: selected files under `skills/deck/html_ppt_general/`
- Upstream: https://github.com/lewislulu/html-ppt-skill
- Copied commit: `f3a8435d3901697d5ac5e64d356c933637e43107`
- License: MIT
- Notice: `skills/deck/html_ppt_general/NOTICE.md`
- License text: `skills/deck/html_ppt_general/vendor/html-ppt-skill/LICENSE`

### README demonstration artifacts

The demonstration PDFs, HTML, video, and their declared music provenance are
documented in `assets/readme/demo/artifacts/NOTICE.md`.

## Installed dependencies

The lockfiles contain the complete dependency versions used by the Python and
Node.js environments. Notable runtime dependencies include:

### HyperFrames

- Package: `hyperframes@0.7.86`
- Upstream: https://github.com/heygen-com/hyperframes
- License: Apache License 2.0

### PyMuPDF / MuPDF

- Package: `pymupdf`
- Upstream: https://github.com/pymupdf/PyMuPDF
- License: GNU Affero General Public License v3.0 or a separate commercial
  license from Artifex Software

PyMuPDF is a direct runtime dependency. Distributors must select and comply
with an applicable PyMuPDF/MuPDF license before redistributing AutoDesign.
This notice does not itself grant a commercial license or satisfy AGPL
obligations.
