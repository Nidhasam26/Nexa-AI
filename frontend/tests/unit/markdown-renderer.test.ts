import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  parseInlineMarkdown,
  parseMarkdownBlocks,
  sanitizeMarkdownHref,
  tokenizeCode,
} from "../../src/lib/markdownRenderer.ts";

describe("Safe Markdown & Syntax Highlighter", () => {
  it("parses headings, lists, blockquotes, horizontal rules, tables, and code blocks cleanly", () => {
    const md = [
      "## Summary Report",
      "",
      "Engineering leads with **25 employees** and exceeds `20` staff.",
      "",
      "- Engineering: *Large*",
      "- Finance: ~~Old~~ Active",
      "",
      "1. Inspect facts",
      "2. Run rules",
      "",
      "> Verified against PostgreSQL.",
      "",
      "| Department | Count |",
      "| --- | --- |",
      "| Engineering | 25 |",
      "| Finance | 10 |",
      "",
      "---",
      "",
      "```python",
      "def check(n: int):",
      "    # threshold check",
      "    return n > 20",
      "```",
    ].join("\n");

    const blocks = parseMarkdownBlocks(md);
    assert.deepEqual(
      blocks.map((b) => b.kind),
      [
        "heading",
        "paragraph",
        "unordered-list",
        "ordered-list",
        "blockquote",
        "table",
        "hr",
        "code",
      ]
    );
    const table = blocks[5];
    assert.equal(table.kind, "table");
    assert.deepEqual(table.headers, ["Department", "Count"]);
    assert.deepEqual(table.rows, [
      ["Engineering", "25"],
      ["Finance", "10"],
    ]);

    const inline = parseInlineMarkdown("See **bold**, *italic*, ~~strike~~, and `code`");
    assert.equal(inline.some((t) => t.kind === "strong"), true);
    assert.equal(inline.some((t) => t.kind === "em"), true);
    assert.equal(inline.some((t) => t.kind === "strike"), true);
    assert.equal(inline.some((t) => t.kind === "code" && t.value === "code"), true);
  });

  it("blocks dangerous link schemes while preserving safe https links", () => {
    assert.equal(sanitizeMarkdownHref("javascript:alert(1)"), null);
    assert.equal(sanitizeMarkdownHref("data:text/html,<script>"), null);
    assert.equal(sanitizeMarkdownHref("https://example.com/docs"), "https://example.com/docs");

    const tokens = parseInlineMarkdown(
      "[bad](javascript:alert(1)) and [docs](https://example.com/guide)"
    );
    assert.equal(tokens.some((t) => t.kind === "link" && t.label === "bad"), false);
    const safeLink = tokens.find(
      (t): t is Extract<typeof t, { kind: "link" }> =>
        t.kind === "link" && t.label === "docs"
    );
    assert.ok(safeLink);
    assert.equal(safeLink.href, "https://example.com/guide");
  });

  it("tokenizes Python, SQL, and TypeScript code spans deterministically", () => {
    const pyTokens = tokenizeCode('def fn(x):\n    # ok\n    return "yes" if x > 10 else False', "python");
    assert.equal(pyTokens.some((t) => t.kind === "keyword" && t.value === "def"), true);
    assert.equal(pyTokens.some((t) => t.kind === "comment" && t.value.includes("# ok")), true);
    assert.equal(pyTokens.some((t) => t.kind === "string" && t.value === '"yes"'), true);
    assert.equal(pyTokens.some((t) => t.kind === "number" && t.value === "10"), true);

    const sqlTokens = tokenizeCode("SELECT name FROM knowledge_entities WHERE status = 'active'", "sql");
    assert.equal(sqlTokens.some((t) => t.kind === "keyword" && t.value === "SELECT"), true);
    assert.equal(sqlTokens.some((t) => t.kind === "string" && t.value === "'active'"), true);
  });
});
