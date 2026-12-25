import type {
  ComparisonOperator,
  ForwardChainResponse,
  RuleConclusion,
  RuleCondition,
  RuleFlagSeverity,
  RuleTerm,
} from "@/types/knowledge";

export interface GuidedRuleInput {
  subjectVar: string;
  relationSlug: string;
  objectMode: "var" | "entity_ref" | "literal";
  objectValue: string;
  objectDatatype: "string" | "number" | "boolean" | "datetime";
  useComparison: boolean;
  compLeftVar: string;
  compOperator: ComparisonOperator;
  compDatatype: "string" | "number" | "boolean" | "datetime";
  compValue: string;
  enableAssertFact: boolean;
  assertSubjectVar: string;
  assertRelationSlug: string;
  assertObjectMode: "entity_ref" | "literal" | "var";
  assertObjectValue: string;
  assertObjectDatatype: "string" | "number" | "boolean" | "datetime";
  enableEmitFlag: boolean;
  flagCode: string;
  flagTargetVar: string;
  flagSeverity: RuleFlagSeverity;
  flagMessageTemplate: string;
}

const VALID_VAR_RE = /^\?[a-z][a-z0-9_]{0,31}$/;

export function formatRuleTerm(term: RuleTerm): string {
  if (term.kind === "var") {
    return term.name;
  }
  if (term.kind === "entity_ref") {
    return term.scope ? `${term.scope}:${term.entity_slug}` : term.entity_slug;
  }
  if (term.kind === "literal") {
    return term.datatype === "number" || term.datatype === "boolean"
      ? term.value
      : `"${term.value}"`;
  }
  return `[${term.values.join(", ")}]`;
}

export function formatRuleConditionSummary(condition: RuleCondition): string {
  if (condition.node_type === "fact_pattern") {
    const prefix = condition.polarity === "negated" ? "NOT " : "";
    return `${prefix}${formatRuleTerm(condition.subject)} --[${condition.relation_slug}]--> ${formatRuleTerm(condition.object)}`;
  }
  if (condition.node_type === "entity_type") {
    return `${formatRuleTerm(condition.entity)} is type "${condition.entity_type}"`;
  }
  if (condition.node_type === "comparison") {
    return `${formatRuleTerm(condition.left)} ${condition.operator} ${formatRuleTerm(condition.right)}`;
  }
  if (condition.node_type === "not") {
    return `NOT (${formatRuleConditionSummary(condition.child)})`;
  }
  if (
    (condition.node_type === "and" || condition.node_type === "or") &&
    Array.isArray(condition.children)
  ) {
    const joiner = condition.node_type === "and" ? " AND " : " OR ";
    return `(${condition.children.map(formatRuleConditionSummary).join(joiner)})`;
  }
  return "Declarative condition";
}

export function formatRuleConclusionSummary(conclusion: RuleConclusion): string {
  if (conclusion.conclusion_type === "assert_fact") {
    const prefix = conclusion.polarity === "negated" ? "NOT " : "";
    return `ASSERT ${prefix}${formatRuleTerm(conclusion.subject)} --[${conclusion.relation_slug}]--> ${formatRuleTerm(conclusion.object)}`;
  }
  return `FLAG "${conclusion.flag_code}" (${conclusion.severity}) on ${formatRuleTerm(conclusion.target)}: ${conclusion.message_template}`;
}

export function buildGuidedRuleAst(
  input: GuidedRuleInput
):
  | {
      ok: true;
      condition: RuleCondition;
      conclusions: RuleConclusion[];
    }
  | { ok: false; error: string } {
  const subjectVar = input.subjectVar.trim();
  const relationSlug = input.relationSlug.trim();
  const objectValue = input.objectValue.trim();

  if (!VALID_VAR_RE.test(subjectVar)) {
    return {
      ok: false,
      error:
        "Subject variable must match ?name using lowercase letters, digits, or underscores (e.g. ?d).",
    };
  }
  if (!relationSlug) {
    return { ok: false, error: "Condition relation slug is required." };
  }
  if (input.objectMode === "var" && !VALID_VAR_RE.test(objectValue)) {
    return {
      ok: false,
      error: "Object variable must match ?name (e.g. ?n).",
    };
  }
  if (input.objectMode !== "var" && !objectValue) {
    return { ok: false, error: "Condition object value or slug is required." };
  }

  const objectTerm: Record<string, unknown> =
    input.objectMode === "var"
      ? { kind: "var", name: objectValue }
      : input.objectMode === "entity_ref"
        ? { kind: "entity_ref", entity_slug: objectValue }
        : {
            kind: "literal",
            value: objectValue,
            datatype: input.objectDatatype,
          };

  const factPattern: Record<string, unknown> = {
    node_type: "fact_pattern",
    subject: { kind: "var", name: subjectVar },
    relation_slug: relationSlug,
    object: objectTerm,
  };

  let condition: Record<string, unknown> = factPattern;

  if (input.useComparison) {
    const leftVar = input.compLeftVar.trim();
    const compVal = input.compValue.trim();
    if (!VALID_VAR_RE.test(leftVar)) {
      return {
        ok: false,
        error: "Comparison left variable must match ?name (e.g. ?n).",
      };
    }
    if (!compVal) {
      return { ok: false, error: "Comparison threshold value is required." };
    }
    if (input.compDatatype === "number" && !Number.isFinite(Number(compVal))) {
      return {
        ok: false,
        error: "Numeric comparison value must be a finite number.",
      };
    }
    condition = {
      node_type: "and",
      children: [
        factPattern,
        {
          node_type: "comparison",
          left: { kind: "var", name: leftVar },
          operator: input.compOperator,
          right: {
            kind: "literal",
            value: compVal,
            datatype: input.compDatatype,
          },
        },
      ],
    };
  }

  const conclusions: Record<string, unknown>[] = [];

  if (input.enableAssertFact) {
    const subj = input.assertSubjectVar.trim();
    const rel = input.assertRelationSlug.trim();
    const objVal = input.assertObjectValue.trim();
    if (!VALID_VAR_RE.test(subj)) {
      return {
        ok: false,
        error: "Assert-fact subject variable must match ?name (e.g. ?d).",
      };
    }
    if (!rel || !objVal) {
      return {
        ok: false,
        error: "Assert-fact relation slug and target value/slug are required.",
      };
    }
    const targetTerm: Record<string, unknown> =
      input.assertObjectMode === "var"
        ? { kind: "var", name: objVal }
        : input.assertObjectMode === "entity_ref"
          ? { kind: "entity_ref", entity_slug: objVal }
          : {
              kind: "literal",
              value: objVal,
              datatype: input.assertObjectDatatype,
            };
    if (input.assertObjectMode === "var" && !VALID_VAR_RE.test(objVal)) {
      return {
        ok: false,
        error: "Assert-fact target variable must match ?name.",
      };
    }
    conclusions.push({
      conclusion_type: "assert_fact",
      subject: { kind: "var", name: subj },
      relation_slug: rel,
      object: targetTerm,
    });
  }

  if (input.enableEmitFlag) {
    const code = input.flagCode.trim();
    const targetVar = input.flagTargetVar.trim();
    const msg = input.flagMessageTemplate.trim();
    if (!code) {
      return { ok: false, error: "Flag code is required." };
    }
    if (!VALID_VAR_RE.test(targetVar)) {
      return {
        ok: false,
        error: "Flag target variable must match ?name (e.g. ?d).",
      };
    }
    if (!msg) {
      return { ok: false, error: "Flag message template is required." };
    }
    conclusions.push({
      conclusion_type: "emit_flag",
      flag_code: code,
      target: { kind: "var", name: targetVar },
      severity: input.flagSeverity,
      message_template: msg,
    });
  }

  if (conclusions.length === 0) {
    return {
      ok: false,
      error: "Enable at least one conclusion (Assert Fact or Emit Flag).",
    };
  }

  return {
    ok: true,
    condition: condition as unknown as RuleCondition,
    conclusions: conclusions as unknown as RuleConclusion[],
  };
}

export function parseRawDeclarativeAstJson(
  conditionJson: string,
  conclusionsJson: string
):
  | {
      ok: true;
      condition: Record<string, unknown>;
      conclusions: Record<string, unknown>[];
    }
  | { ok: false; error: string } {
  let parsedCondition: unknown;
  let parsedConclusions: unknown;
  try {
    parsedCondition = JSON.parse(conditionJson);
  } catch {
    return {
      ok: false,
      error: "Condition must be valid declarative JSON (never executable code).",
    };
  }
  try {
    parsedConclusions = JSON.parse(conclusionsJson);
  } catch {
    return {
      ok: false,
      error: "Conclusions must be a valid declarative JSON array.",
    };
  }

  if (
    !parsedCondition ||
    typeof parsedCondition !== "object" ||
    Array.isArray(parsedCondition) ||
    typeof (parsedCondition as Record<string, unknown>).node_type !== "string"
  ) {
    return {
      ok: false,
      error:
        'Condition JSON must be an object with a declarative "node_type" (fact_pattern, comparison, and, or, not).',
    };
  }
  if (!Array.isArray(parsedConclusions) || parsedConclusions.length === 0) {
    return {
      ok: false,
      error: "Conclusions JSON must be a non-empty array of conclusion objects.",
    };
  }
  for (const item of parsedConclusions) {
    if (
      !item ||
      typeof item !== "object" ||
      Array.isArray(item) ||
      typeof (item as Record<string, unknown>).conclusion_type !== "string"
    ) {
      return {
        ok: false,
        error:
          'Every conclusion must be an object with "conclusion_type" ("assert_fact" or "emit_flag").',
      };
    }
  }
  return {
    ok: true,
    condition: parsedCondition as Record<string, unknown>,
    conclusions: parsedConclusions as Record<string, unknown>[],
  };
}

export function formatSkippedStepReasons(preview: ForwardChainResponse): string[] {
  const steps = preview.trace.steps ?? [];
  const seen = new Set<string>();
  const messages: string[] = [];

  for (const step of steps) {
    for (const reason of step.skipped_reasons ?? []) {
      const key = `${step.rule_slug}::${reason}`;
      if (seen.has(key)) {
        continue;
      }
      seen.add(key);

      if (reason.startsWith("unresolved_relation:")) {
        const relSlug = reason.slice("unresolved_relation:".length);
        messages.push(
          `Rule "${step.rule_slug}" could not resolve relation "${relSlug}" — create "${relSlug}" in Knowledge Base → Entities & Relations.`
        );
      } else if (reason.startsWith("unresolved_entity:")) {
        const entSlug = reason.slice("unresolved_entity:".length);
        messages.push(
          `Rule "${step.rule_slug}" matched facts, but target entity "${entSlug}" was not found in Knowledge Base (create "${entSlug}" or switch conclusion Target Type to Literal Value).`
        );
      } else {
        messages.push(`Rule "${step.rule_slug}" skipped derivation (${reason}).`);
      }
    }
  }
  return messages;
}
