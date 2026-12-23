An independent reader, who saw only the Lean code and never the source, wrote the read-back below of what the code literally asserts. Compare it with the source and decide whether the Lean theorem formalizes the source faithfully. Check both directions: every hypothesis and the conclusion of the source appear in the Lean theorem, and nothing extra, weaker, or vacuous was introduced; the definitions encode the objects of the source and not a simplification of them. The proof is not written yet, so the `sorry` is expected and is not a discrepancy.

<source>
{statement}
</source>

<lean>
{lean}
</lean>

<readback>
{reading}
</readback>
{library}
Lean was asked about the statement without a model: {evidence}

Reply with a first line `Verdict: FAITHFUL`, `Verdict: REVISE`, or `Verdict: UNCERTAIN`. For REVISE, list each discrepancy and how to repair it. UNCERTAIN is only for a source that admits several readings or a question that you cannot settle; name the question, the readings, and what would decide between them.
