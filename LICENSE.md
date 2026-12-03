# Licence requirements: plugin-integrator-massive

What this repository's licence allows, what the parts that are not ours ask, and what the data it fetches allows.

## This repository's code

The code in this repository is released under the BSD Zero Clause License (**0BSD**); the full text is in
[LICENSE](LICENSE). You may use, copy, modify and distribute it for any purpose, with or without fee, with no
conditions at all: no notice to keep, no credit to give. It comes with no warranty.

The copyright holder (the Liminal authors, pcxmac-dev) may release future versions under a stricter licence. Every
version already released stays 0BSD for good. Outside contributions are accepted only under 0BSD terms that keep that
freedom: a contribution is licensed under 0BSD, and may be released later under a stricter licence with the rest.

## Third-party parts in this repository

None. The tests hold a few rows written in the provider's formats (codes, names, dates, prices) to feed a fake session; no file of the provider's is copied in.

## Dependencies (installed, not included)

Declared in `pyproject.toml`: only `liminal-libs`, and `pytest` for the tests.

- `liminal-libs` (>= 1.49.0): Liminal's own library, 0BSD under the same decision (D21); its own LICENSE.md lists what it brings in (pandas, numpy, requests and others).
- `requests` (Apache-2.0): imported directly by `src/plugin_integrator_massive/client.py`, but not declared here; it arrives through `liminal-libs`, with its own dependencies charset-normalizer (MIT), idna (BSD-3-Clause), urllib3 (MIT) and certifi (MPL-2.0).
- `pytest` (>= 8, MIT): the `dev` extra, for the tests only.
- The CI workflow (`.github/workflows/ci.yml`) uses GitHub's `actions/checkout@v4` and `actions/setup-python@v5`: build-time only, never shipped; their licence is UNKNOWN (to check).

The packages above are notice-only (MIT, BSD, Apache-2.0): whoever redistributes them keeps their licence and copyright notices. Nothing here ships any of them; pip installs them. The exception is certifi (MPL-2.0, file-level copyleft), which comes with requests: unmodified and installed by pip it asks nothing; whoever ships its files ships them with the MPL-2.0 text and says where their source is, and whoever changes them publishes those files under the MPL-2.0.

## Software and services it drives

The plugin starts and links no program: it only sends HTTPS requests, through `liminal-libs`' clients. The services below are run by their providers. Liminal ships nothing of theirs and passes on no right in their data: the user opens the Massive account, chooses the plan and accepts Massive's terms.

- Massive's REST API (formerly Polygon.io), `https://api.massive.com`, with the user's own key: [terms of service](https://massive.com/terms) and the user's plan.

## Data terms

What the provider allows, as this repository states it; points marked "to confirm" come from general knowledge of the provider and are to be checked against its current terms and the user's own plan or agreement. These terms bind whoever fetches and uses the data, not this code: the code is 0BSD.

### Massive: stocks, indices, currencies, crypto and futures bars, reference data

Terms: Massive's [terms of service](https://massive.com/terms) and the user's plan.

Stated in this repository: "your Massive plan's terms"; their content is not summarised (`__init__.py`, `apis.py`).

- **Personal use:** known, to confirm: yes, one non-professional user on an individual plan.
- **Commercial use:** known, to confirm: needs a Massive business plan and the exchanges' licences.
- **Redistribution:** known, to confirm: no, nor display to anyone else.
- **Attribution:** not stated (to confirm).

Known, to confirm: the data behind it carries its sources' own conditions too: CTA/UTP for stocks, the index owners for indices, CME for futures (options are not used).

For Liminal: store it and show it only to the person whose account or key fetched it; never to another Liminal user, a shared or hosted instance, an export, a public repository or anything commercial.

### Massive: headlines (the `massive-news` publisher)

Terms: Massive's terms, and each publisher's copyright in its own headline.

Stated in this repository: the same plan terms; each headline is kept as its title, publisher's name and link, with no summary.

- **Personal use:** yes, the key holder reading them.
- **Commercial use:** no (to confirm).
- **Redistribution:** no: they are third-party publishers' content.
- **Attribution:** name the publisher with each headline.

For Liminal: show them to the key holder only, each with its publisher named.

### Massive: company logos (`branding.icon_url`)

Terms: Massive's terms for the copies it serves (its terms for branding images are UNKNOWN, to check); each logo is also its company's trademark and artwork.

Stated in this repository: the call is declared in `apis.py` ("the company icon beside a ticker"); `liminal-libs` downloads each icon once and keeps it locally, and the charts app shows it beside its ticker. No licence for the images is recorded.

- **Personal use:** yes, to identify a company to the key holder.
- **Commercial use:** no.
- **Redistribution:** no: never in a public repository, an export or a shared or hosted instance.
- **Attribution:** not applicable; never use a logo as Liminal's own mark.

For Liminal: show logos only to the key holder, only to name the company. The app's own lettered tiles are the replacement where that is not enough.

Liminal's master licence summary: https://github.com/pcxmac-dev/liminal/blob/main/LICENSES.md
