Write an informalization of a machine-checked {kind}: a self-contained mathematical text, for research mathematicians, that states the result and proves it through the lemmas of the formal proof, entirely in natural mathematical language. The reader will not read Lean; the text must let them understand every lemma and the whole argument.

<source>
{statement}
</source>

<argument>
{argument}
</argument>

<lean>
{lean}
</lean>

<lemmas>
{lemmas}
</lemmas>
{feedback}
Write the file `informal.md` in Markdown, with mathematics in LaTeX between `$` or `$$`, in three sections.
1. `## Setting`: the objects of the Lean file (its definitions) in standard notation, with the same content; then the result as **Theorem**, stated exactly as the theorem `solution` states it, with a sentence on how it relates to the source statement if they differ.
2. `## Lemmas`: every lemma listed above, in the listed order, as **Lemma n** (with a short descriptive title), its statement, and its proof.
3. `## Proof of the theorem`: the proof of the theorem from the lemmas, following the proof of `solution`, citing the lemmas by number; then a short paragraph that relates the argument to the source's argument and states where it deviates.

Each statement says exactly what its Lean statement says: all hypotheses, quantifiers, and types, with the same strength. Each proof is the mathematical argument of its Lean proof at the level of a careful paper: the lemmas and defining relations it uses and the key computations. Do not mention Lean, tactics, or identifiers of the code; use names from mathematics, and absorb a helper declaration into the proof that uses it. Write in formal, connected sentences. After writing the file, reply with one line, which is not part of the file.
