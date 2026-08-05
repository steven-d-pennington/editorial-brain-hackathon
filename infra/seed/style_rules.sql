-- Style rule set for check C4 (PRD FR8-C4) — the "AI-prose signature" checklist, stored as data
-- rather than code so rules can be added without a redeploy.
--
-- Apply with: make seed   (idempotent — UPSERT)
--
-- DISCLOSURE (PRD §3, "new work only"): these rules are a codification of the owner's pre-existing
-- editorial checklist, used here as data/configuration. The PRD requires that reuse be disclosed;
-- the README carries the disclosure for judges.
--
-- Detection modes (ADR-005):
--   detector NULL -> `pattern` is a Python regex, matched case-insensitively against each segment.
--                    The matched text becomes the quoted span in the finding.
--   detector SET  -> a named aggregate detector in src/editorial_brain/review/style.py, which reads
--                    `pattern` as its parameter. Aggregates look at the whole draft, not one segment.
--
-- Severity semantics:
--   error — never ship this; it reads as machine-generated
--   warn  — usually wrong, occasionally intentional; human decides
--   info  — worth a look in aggregate, not individually

UPSERT INTO style_rules (rule_id, rule_text, severity, example_violation, pattern, detector) VALUES
  (1, 'No "it''s not just X, it''s Y" construction. State the claim directly.',
      'error',
      'It''s not just a technology story, it''s a story about people.',
      '\bnot just\b[^.!?]{1,80}?,\s*(?:it|that|this)''?s\b',
      NULL),

  (2, 'Ban "delve", "dive into", "unpack", "explore" as transitions into a topic.',
      'error',
      'Let''s delve into what that means for the industry.',
      '\b(?:delve into|delve|dive into|let''s unpack|let''s explore)\b',
      NULL),

  (3, 'No "in today''s rapidly evolving landscape" or any variant of "in an era of".',
      'error',
      'In today''s rapidly evolving AI landscape, governance matters more than ever.',
      '\bin (?:today''?s\b[^.!?]{0,40}?\b(?:landscape|world|era|age)|an era of|a world (?:of|where))\b',
      NULL),

  -- Conservative on purpose (ADR-005): matches comparative triples, the common form. Judging whether
  -- a third item "adds nothing" is not regex work, and an over-eager warn rule gets C4 muted wholesale.
  (4, 'No tricolon padding — three-item lists where the third item adds nothing.',
      'warn',
      'It''s faster, cheaper, and more efficient.',
      '\b\w+er,\s+\w+er,?\s+and\s+(?:more\s+\w+|\w+er)\b',
      NULL),

  (5, 'No "that said" / "that being said" as a paragraph opener more than once per script.',
      'warn',
      'That said, there are real concerns here.',
      'that (?:said|being said)',
      'repeat_phrase'),

  (6, 'Avoid "the reality is" and "the truth is" as throat-clearing before a claim.',
      'warn',
      'The reality is that most deployments never reach production.',
      '\bthe (?:reality|truth) is\b',
      NULL),

  (7, 'No rhetorical question immediately answered by the same speaker.',
      'warn',
      'So what does that mean? It means the incentives are broken.',
      '\?\s+(?:it|that|this|the answer)\b[^.!?]{0,80}[.!?]',
      NULL),

  (8, 'Em-dash density: no more than two em-dashes per speaker turn.',
      'info',
      'The model — which nobody audited — shipped anyway — and then it broke.',
      '2',
      'em_dash_density'),

  (9, 'No "crucial", "pivotal", "vital" as intensifiers. Say why it matters instead.',
      'info',
      'This is a crucial moment for the industry.',
      '\b(?:crucial|pivotal|vital)\b',
      NULL),

  (10, 'Panelists do not summarize their own point after making it.',
       'warn',
       'So, in short, the incentives are misaligned.',
       '\b(?:in short|to summari[sz]e|the point being)\b',
       NULL)
;
