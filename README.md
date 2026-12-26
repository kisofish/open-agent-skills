# Open Agent Skills

A small collection of reusable skills for AI agents, maintained by
[kisofish](https://github.com/kisofish). Each skill is a self-contained
`SKILL.md` playbook: when to use it, the steps to follow, and the failure
modes to avoid. They are written to be agent-agnostic — drop a skill folder
into your agent's skills directory, or paste the playbook into its
instructions.

## Skills

| Skill | What it does |
| --- | --- |
| [book-skill-distillation](skills/book-skill-distillation/SKILL.md) | Distill a book into a usable skill from the original text, with quotes checked against speaker and chapter, and clear method boundaries. |
| [simons-quant-thinking](skills/simons-quant-thinking/SKILL.md) | Jim Simons' quantitative thinking framework from *The Man Who Solved the Market*: clean data first, statistical signals, one combined model, automated execution, explicit invalidation rules. Framework only, no trading system. |
| [simplified-chinese-output](skills/simplified-chinese-output/SKILL.md) | Keep Chinese output in Simplified characters, with a distinct-character check and a tool scan of the exact final draft before sending. |
| [safe-record-inspection](skills/safe-record-inspection/SKILL.md) | Inspect application, order, or message record lists in a browser without deleting records or sending a greeting by misclick. |
| [exact-template-completion](skills/exact-template-completion/SKILL.md) | Fill a user-supplied field template in its exact labels and order, keep sensitive values exactly as stated, and state sight limits plainly. |
| [cross-border-sourcing-rfq](skills/cross-border-sourcing-rfq/SKILL.md) | Run a cross-border B2B sourcing request: seller verification, quantity credibility, export-control screening, a seller-language RFQ, verified sending, and a scheduled reply comparison. |
| [ok-limit-up](skills/ok-limit-up/SKILL.md) | A-share limit-up relay ("1进2") quant workbench: strict no-lookahead backtest and daily signal scripts with three parameter presets, strategy rules, backtest results, and a data contract. Research tool only, not investment advice. |

## Using a skill

Copy the skill folder into the directory your agent loads skills from, or
reference the `SKILL.md` file directly in your agent's instructions. Skills
assume the agent can browse, run shell commands, and ask the user before
irreversible actions; adapt tool names to your runtime.

## Contributing

Issues and pull requests are welcome. Please keep skills generic: no personal
data, no credentials, no employer- or account-specific details.

## License

[MIT](LICENSE)
