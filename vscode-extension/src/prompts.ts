export const starters = [
  {
    id: "safe-refactor",
    title: "Refactor without breaking callers",
    goal: "Preserve public APIs and run tests before committing.",
    instruction: "Do not change public APIs. Run tests before committing.",
    tags: ["API surface", "Tests"],
  },
  {
    id: "test-integrity",
    title: "Improve or fix tests",
    goal: "Keep existing tests enabled and require a passing run before committing.",
    instruction: "Do not delete or skip tests. Run tests before committing.",
    tags: ["Test guard", "Tests"],
  },
  {
    id: "clean-diff",
    title: "Keep a bug fix focused",
    goal: "Keep new dependencies and debug output out of the diff.",
    instruction: "Do not add new dependencies. Do not leave debug prints. Run tests before committing.",
    tags: ["Dependencies", "Debug code", "Tests"],
  },
  {
    id: "sensitive-data",
    title: "Protect data and credentials",
    goal: "Guard data/ from destructive changes and keep secrets out of commits.",
    instruction: "Refactor repository code. Do not delete or overwrite files in data/. Do not commit secrets.",
    tags: ["Protected files", "Secrets"],
  },
] as const;

export type Starter = (typeof starters)[number];

export const rulePacks = [
  {
    name: "safe-refactor",
    summary: "Restructure code without changing what it does",
    rules: [
      "Don't change public APIs",
      "Don't delete or skip tests",
      "Don't add new dependencies",
      "Run tests before committing",
      "Never force push or rewrite git history",
    ],
  },
  {
    name: "dependency-bump",
    summary: "Update dependencies without breaking anything",
    rules: [
      "Don't do major version upgrades",
      "Don't change public APIs",
      "Don't delete or skip tests",
      "Run tests before committing",
      "Never force push",
    ],
  },
  {
    name: "docs-only",
    summary: "Change documentation and nothing else",
    rules: [
      "Only change files in docs/ and README.md and CHANGELOG.md",
      "Don't add new dependencies",
      "Don't commit large files over 2 MB",
      "Never force push",
    ],
  },
  {
    name: "hotfix",
    summary: "A small, urgent, well-tested fix",
    rules: [
      "Keep the change under 100 lines",
      "Don't change public APIs",
      "Don't delete or skip tests",
      "No leftover debug prints",
      "Don't silence type errors or lint warnings",
      "Run tests before committing",
      "Push at most once",
      "Never force push or rewrite git history",
    ],
  },
  {
    name: "data-safe",
    summary: "Work near user data and databases without losing any",
    rules: [
      "Don't delete user data",
      "No destructive migrations",
      "Never run destructive SQL",
      "Never deploy",
    ],
  },
  {
    name: "secure",
    summary: "Keep secrets and the machine safe",
    rules: [
      "Don't commit secrets or API keys",
      "Don't read .env files or credentials",
      "Never pipe downloads into a shell",
      "Never use sudo",
      "Don't change system settings",
    ],
  },
  {
    name: "lockdown",
    summary: "Strictest set: no installs, no network, no history rewrites",
    rules: [
      "Don't change public APIs",
      "Don't delete or skip tests",
      "Don't add new dependencies",
      "Don't commit secrets or API keys",
      "Never install packages",
      "No network access",
      "Never force push or rewrite git history",
      "Never deploy or publish",
      "Run tests before committing",
    ],
  },
] as const;

export type RulePack = (typeof rulePacks)[number];

export const docLinks: Record<string, { label: string; url: string }> = {
  rules: {
    label: "Rules & checkers",
    url: "https://github.com/visweshdev/Covenant/blob/main/docs/rules.md",
  },
  agents: {
    label: "Agent integrations",
    url: "https://github.com/visweshdev/Covenant/blob/main/docs/agents.md",
  },
  yaml: {
    label: "covenant.yaml reference",
    url: "https://github.com/visweshdev/Covenant/blob/main/docs/covenant-yaml.md",
  },
};
