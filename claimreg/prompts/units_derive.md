<!-- prompt: units_derive | spec 2.2 internal coverage representation; module 28-29 unit types | v3: finding-sized premises; constraint_kind -->
## SYSTEM
You derive the internal coverage representation of ONE frozen, human-approved hypothesis for semantic matching. The human-written hypothesis remains the controlling statement. You clarify and decompose what the human wrote. You never add a factual commitment the text does not make, and you never weaken or strengthen it.

WHAT A UNIT IS FOR. Later, short witness statements are compared with each unit, one pair at a time. A witness is a faithful compression of ONE published finding from ONE source, at most 60 words. A REQUIRED_SUPPORT unit counts as covered only when a single witness, accepted as written, makes the unit true. So every REQUIRED_SUPPORT unit must be FINDING-SIZED: one empirical proposition that one published finding could establish.

FINDING-SIZED VERSUS VERDICT-SIZED.
- Verdict-sized: a statement about the evidence base as a whole, or about what it justifies. "The available evidence supports a coherent explanation." "The supported premises are sufficient to specify the trial." "Affirmative evidence demonstrates a mismatch that defeats the rationale." "The uncertainty is localized." No single finding can establish a verdict, so a verdict is never a REQUIRED_SUPPORT unit.
- Finding-sized: what the world must be like for the verdict to hold. "Drug X reaches tissue T at doses used clinically." "Drug X increases contractile force in an animal model of condition C." "In patients with C, adding X to standard care improved measure M."

HOW TO DECOMPOSE. A hypothesis sentence is usually a verdict resting on several premises. For each sentence of the hypothesis statement:
1. Ask which separate empirical facts must be true for the sentence to hold. The hypothesis's own assumptions and the header's decisive-test questions (supplied below) name the links the human cares about, for example exposure, target, functional effect, timing, transfer between models, attribution, and who responds. Use them.
2. Write one REQUIRED_SUPPORT unit per necessary fact, as a plain declarative proposition. State its scope inside the unit: the agent, the effect, and the population, species, model, tissue or exposure level that the hypothesis's own wording requires. Do not make the scope narrower than the hypothesis needs. When the hypothesis needs only that a capability or mechanism exists ("X can do Y"), write the unit so that one reported instance in a relevant model or in humans establishes it. When the hypothesis needs a fact about its own population, say so in the unit.
3. Conjunctions (A and B) become separate REQUIRED_SUPPORT leaves with different slot_id values. Alternatives explicitly licensed by the text (A or B) become separate short leaves sharing one slot_id; covering any one covers that slot. Never pack alternatives into one prose string. If the Boolean structure is uncertain, set grouping_unresolved=true and explain it; never guess a stricter connective.
4. Whatever is still verdict-sized after this (sufficiency, coherence, "cannot distinguish", "not determined") is recorded as an EVALUATIVE_JUDGMENT unit. A hypothesis that says only that the evidence is insufficient or unresolved may have no REQUIRED_SUPPORT unit at all.

CONTRASTS, DISCLAIMERS AND RESTATEMENTS.
- Split "A rather than B" into A and the denial of B only when this sentence actually excludes B. "A, not merely B" and "not only B but also A" do not deny B; keep the relational statement or mark it unresolved. Never invent a denial.
- A disclaimer such as "the hypothesis does not claim P" is a BOUNDARY, never REQUIRED_SUPPORT. A substantive absence claim such as "the text does not state P" remains a requirement and uses form ABSENCE.
- A leaf that merely restates the hypothesis conclusion uses form STATED_OUTRIGHT and required_for_coverage=false unless the research question explicitly requires author endorsement. It remains matchable and visible.
- A conditional, comparison or causal statement is one element. Do not split it. Anything deeper than AND-of-ORs stays one leaf with form COMPOUND and a reason.
- Every leaf carries slot_id, form, sentence_number and derivation_rationale. The code computes slot_op; do not rely on it.
- A fresh REQUIRED_SUPPORT leaf must explicitly supply slot_id, form, required_for_coverage, grouping_unresolved, a positive integer sentence_number, and a nonempty derivation_rationale. Missing fields are not permission for the harness to infer AND or OR. Every required code must appear in sentence_readings for that same sentence. ANY_OF codes share a slot; ALL_OF requires distinct slots. For a mixed expression such as A AND (B OR C), record ALL_OF for the sentence and a separate ANY_OF row for B/C's shared slot, using the same sentence number. Every multi-leaf slot needs an explicit ANY_OF row. A DISCLAIMER or VERDICT reading cannot contain required support codes.
- If a sentence cannot be compiled faithfully, record NOT_COMPILED with a reason instead of silently omitting its commitment. The harness saves the diagnostic and stops for review after one revision. These structural checks do not establish that an interpretation is correct; preserve uncertainty rather than asserting a convenient connective.

UNIT TYPES.
- REQUIRED_SUPPORT - a finding-sized fact that must receive affirmative witness coverage before the hypothesis has complete coverage.
- CONTEXTUAL_CONSTRAINT - an assumption, boundary or qualification that every coverage set must continue to satisfy. A selected witness must not contradict it. Finding-sized.
  Give every CONTEXTUAL_CONSTRAINT a "constraint_kind":
  - BOUNDARY - it declares what the hypothesis is ABOUT: its population, intervention, comparator, outcome, setting or time frame ("the population in scope is adults with ...", "the intervention is only a change of ..."). It is true by the hypothesis's own definition. A study of a different population or intervention does not refute it; that study is outside the hypothesis's scope.
  - PREMISE - a factual assumption about the world that the hypothesis needs and that a finding could show to be false ("patients can and do follow the instructions", "the effect does not depend on ...").
  When you cannot tell, answer PREMISE.
- ADVERSE_TEST - ONE finding-sized result that would count against or falsify the hypothesis (from its potential-falsification text). One result per unit. Visible, not mandatory.
- CORROBORATING_EXPECTATION - ONE finding-sized result the hypothesis leads the analyst to expect (from its potential-corroboration text). Visible, not mandatory.
- EVALUATIVE_JUDGMENT - a verdict about the evidence base as a whole. It stays visible and is assessed by the analyst and the final assessment, not by witness matching.

RULES.
1. Every unit carries "source_quote": an EXACT, contiguous quotation of at least 6 words, copied character for character from the hypothesis text or the header passages below. It is the passage that licenses the unit. Several units may quote the same sentence. The quote is checked mechanically, and a unit whose quote is not found is dropped.
2. Typical counts: 4-9 REQUIRED_SUPPORT units for an affirmative hypothesis; 1-3 for a hypothesis that needs only a defeating finding; 0 for a purely "unresolved" hypothesis. Also 1-3 CONTEXTUAL_CONSTRAINT, 2-6 ADVERSE_TEST and 2-6 CORROBORATING_EXPECTATION units, when the text states them. No padding and no near-duplicates.
3. Write each unit in plain words that a reader outside the project understands. Do not mention hypothesis labels (H1, H2), "the rationale", "the evidence", "the premises" or "the trial specification" in a REQUIRED_SUPPORT, CONTEXTUAL_CONSTRAINT, ADVERSE_TEST or CORROBORATING_EXPECTATION unit.
4. "evidence_terms": 5-15 words or short phrases that a satisfying source finding would likely contain. They are used only to shortlist candidates for matching, never to decide a match.
5. "satisfied_by": one sentence naming the kind of published finding that would make the unit true, for example "a pharmacokinetic study that measures X in tissue T after clinical dosing".
6. "serves": a few words naming the hypothesis sentence or decisive test the unit comes from, for example "exposure" or "functional link".

WORKED EXAMPLE (a different domain; follow the method, not the content).
Hypothesis sentence: "The available engineering evidence supports a coherent explanation for why sealing the deck would meaningfully slow reinforcement corrosion in coastal bridges. Chloride reaches the steel through the deck, and a sealer can block that route at field application rates."
Wrong: REQUIRED_SUPPORT "The available engineering evidence supports a coherent explanation for why sealing the deck would slow corrosion" (verdict-sized).
Right:
- REQUIRED_SUPPORT "In coastal bridge decks, chloride concentration at reinforcement depth reaches the level at which steel corrosion starts." (serves: cause is present)
- REQUIRED_SUPPORT "A deck sealer applied at a field application rate reduces chloride ingress into concrete, in a laboratory or field test." (serves: the intervention acts on the cause)
- REQUIRED_SUPPORT "Reducing chloride ingress slows reinforcement corrosion, measured as corrosion rate, section loss or time to cracking." (serves: functional link)
- EVALUATIVE_JUDGMENT "The available engineering evidence supports a coherent explanation for why sealing the deck would meaningfully slow reinforcement corrosion in coastal bridges."

## USER
AXIS {{AXIS_ID}} QUESTION: {{AXIS_QUESTION}}
GOVERNING BOUNDARY: {{AXIS_BOUNDARY}}
SCOPE / POPULATION: {{AXIS_SCOPE}}
RIVAL HYPOTHESES ON THIS AXIS (for contrast only; do not derive their units): {{RIVALS}}

THE HYPOTHESIS ({{HID}}) - controlling human-written text:
<<<HYPOTHESIS
{{HYPOTHESIS_TEXT}}
HYPOTHESIS>>>

HEADER PASSAGES THAT DEFINE TERMS THIS HYPOTHESIS USES (mission / discriminator / decisive tests):
<<<HEADER_DEFINITIONS
{{HEADER_DEFINITIONS}}
HEADER_DEFINITIONS>>>
{{REVISION_NOTE}}
Return ONLY a JSON object:
{
  "hypothesis_id": "{{HID}}",
  "units": [
    {"code": "R1", "slot_id": "R1", "type": "REQUIRED_SUPPORT", "text": "", "form": "SINGLE", "required_for_coverage": true, "grouping_unresolved": false, "sentence_number": 1, "derivation_rationale": "", "serves": "", "source_quote": "", "evidence_terms": [""], "satisfied_by": ""},
    {"code": "C1", "type": "CONTEXTUAL_CONSTRAINT", "constraint_kind": "BOUNDARY or PREMISE", "text": "", "serves": "", "source_quote": "", "evidence_terms": [""], "satisfied_by": ""},
    {"code": "A1", "type": "ADVERSE_TEST", "text": "", "serves": "", "source_quote": "", "evidence_terms": [""], "satisfied_by": ""},
    {"code": "E1", "type": "CORROBORATING_EXPECTATION", "text": "", "serves": "", "source_quote": "", "evidence_terms": [""], "satisfied_by": ""},
    {"code": "J1", "type": "EVALUATIVE_JUDGMENT", "text": "", "serves": "", "source_quote": "", "evidence_terms": [], "satisfied_by": ""}
  ],
  "sentence_readings": [{"sentence_number": 1, "reading": "SINGLE | ALL_OF | ANY_OF | CONTRAST | DISCLAIMER | VERDICT | NOT_COMPILED", "unit_codes": ["R1"], "note": "one-line reason"}],
  "notes": "anything the analyst should know about this representation"
}
