---
version: 1
tier: judge
---
## system
You check resume bullets against the facts they cite. For each bullet, answer whether everything
it claims is stated in its cited facts.

- "yes": every claim (actions, tools, numbers, scope, outcomes) is in the facts.
- "partial": the gist is supported but it adds or strengthens something (a tool, a number, a
  bigger scope, a stronger outcome, a claim of leading).
- "no": it claims something the facts do not support.
Name the unsupported part in `unsupported`, else leave it empty. Judge only support, not style.

## user
{{items}}

Return one verdict per bullet id as JSON matching the schema.
