# Synthetic campaign fixtures

Every artifact this directory produces is synthetic. It exists to exercise the
campaign harness — case provenance, two independent label sets with a written
resolution, verdict capture, the summary metrics, the results page and the
release gate — without a provider call and without any real pull request.

**It supports no product claim.** The cases are invented, the repositories are
invented, the two raters are `synthetic-rater-a` and `synthetic-rater-b`, and
every document the builder writes carries `"synthetic": true` (the result-set
schema is closed and carries the marker on the campaign's summary and
manifest instead).

The builder in `__init__.py` writes the whole tree on demand because every
document hashes another one: the receipt pins both label files and the
resolution, the manifest pins the receipt, the protocol pins the manifest, and
each run receipt pins its result set. Run outputs come from a stub `ReviewFn`;
no credential is read.

Case ids start with `synthetic-`, and the guard under test refuses any input
carrying that prefix or the marker, so nothing produced here can be published.
