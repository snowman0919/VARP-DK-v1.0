# G10 DDR3L provenance inputs

This directory retains the exact bytes used for the G10 DDR timing review.
The official Micron transaction establishes metadata identity. The mirror
supplies reviewable PDF bytes because the official DAM path redirects through
login and publishes no content hash.

No byte-equality claim is made between the mirror and the official DAM object.
The scientific input lock remains unacceptable until two distinct human
reviewers each produce an accepted bridge-review record. Each record must
identify the reviewed PDF and selected-record SHA-256 values and attest that
the PDF internally shows:

- Micron Technology, Inc.;
- title `4Gb: x4, x8, x16 DDR3L SDRAM`;
- document code `09005aef85af8fa8`;
- revision `Rev. R 09/18`;
- the x8 family and date lineage matching the selected official record.

The response headers are retained verbatim as required by the locked
scientific contract. Their transport date and anonymous session-cookie values
are provenance bytes, not authentication material and not normalized
scientific observations.
