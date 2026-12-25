export type InlineMarkdownToken =
  | { kind: "text"; value: string }
  | { kind: "code"; value: string }
  | { kind: "strong"; children: InlineMarkdownToken[] }
  | { kind: "em"; children: InlineMarkdownToken[] }
  | { kind: "strike"; children: InlineMarkdownToken[] }
  | { kind: "link"; label: string; href: string };

export type MarkdownBlock =
  | { kind: "heading"; level: 1 | 2 | 3 | 4; text: string }
  | { kind: "paragraph"; text: string }
  | { kind: "blockquote"; text: string }
  | { kind: "unordered-list"; items: string[] }
  | { kind: "ordered-list"; items: string[] }
  | { kind: "table"; headers: string[]; rows: string[][] }
  | { kind: "hr" }
  | { kind: "code"; language: string; code: string };

export type CodeTokenKind =
  | "comment"
  | "string"
  | "keyword"
  | "number"
  | "type"
  | "plain";

export interface CodeToken {
  kind: CodeTokenKind;
  value: string;
}

const SAFE_URL_PROTOCOLS = new Set(["http:", "https:"]);

export function sanitizeMarkdownHref(rawHref: string): string | null {
  const trimmed = rawHref.trim();
  if (!trimmed) {
    return null;
  }
  try {
    const parsed = new URL(trimmed);
    return SAFE_URL_PROTOCOLS.has(parsed.protocol.toLowerCase()) ? parsed.toString() : null;
  } catch {
    return null;
  }
}

export function parseInlineMarkdown(raw: string): InlineMarkdownToken[] {
  if (!raw) {
    return [];
  }
  const tokens: InlineMarkdownToken[] = [];
  let cursor = 0;

  const pushText = (chunk: string) => {
    if (!chunk) {
      return;
    }
    const last = tokens[tokens.length - 1];
    if (last && last.kind === "text") {
      last.value += chunk;
    } else {
      tokens.push({ kind: "text", value: chunk });
    }
  };

  while (cursor < raw.length) {
    // 1. Inline code span
    if (raw[cursor] === "`") {
      const end = raw.indexOf("`", cursor + 1);
      if (end > cursor + 1 && !raw.slice(cursor + 1, end).includes("\n")) {
        tokens.push({ kind: "code", value: raw.slice(cursor + 1, end) });
        cursor = end + 1;
        continue;
      }
    }

    // 2. Markdown link [label](https://...)
    if (raw[cursor] === "[") {
      const closeBracket = raw.indexOf("]", cursor + 1);
      if (
        closeBracket > cursor + 1 &&
        raw[closeBracket + 1] === "(" &&
        !raw.slice(cursor + 1, closeBracket).includes("\n")
      ) {
        const closeParen = raw.indexOf(")", closeBracket + 2);
        if (closeParen > closeBracket + 2) {
          const label = raw.slice(cursor + 1, closeBracket);
          const safeHref = sanitizeMarkdownHref(raw.slice(closeBracket + 2, closeParen));
          if (safeHref) {
            tokens.push({ kind: "link", label, href: safeHref });
            cursor = closeParen + 1;
            continue;
          }
        }
      }
    }

    // 3. Bold **...**
    if (raw.startsWith("**", cursor)) {
      const end = raw.indexOf("**", cursor + 2);
      if (end > cursor + 2 && !raw.slice(cursor + 2, end).includes("\n")) {
        tokens.push({
          kind: "strong",
          children: parseInlineMarkdown(raw.slice(cursor + 2, end)),
        });
        cursor = end + 2;
        continue;
      }
    }

    // 4. Strikethrough ~~...~~
    if (raw.startsWith("~~", cursor)) {
      const end = raw.indexOf("~~", cursor + 2);
      if (end > cursor + 2 && !raw.slice(cursor + 2, end).includes("\n")) {
        tokens.push({
          kind: "strike",
          children: parseInlineMarkdown(raw.slice(cursor + 2, end)),
        });
        cursor = end + 2;
        continue;
      }
    }

    // 5. Italic *...*
    if (raw[cursor] === "*" && raw[cursor + 1] !== "*") {
      const end = raw.indexOf("*", cursor + 1);
      if (
        end > cursor + 1 &&
        raw[end - 1] !== " " &&
        !raw.slice(cursor + 1, end).includes("\n")
      ) {
        tokens.push({
          kind: "em",
          children: parseInlineMarkdown(raw.slice(cursor + 1, end)),
        });
        cursor = end + 1;
        continue;
      }
    }

    pushText(raw[cursor]);
    cursor += 1;
  }

  return tokens;
}

function splitTableCells(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  return trimmed.split("|").map((cell) => cell.trim());
}

function isTableSeparatorLine(line: string): boolean {
  const trimmed = line.trim();
  if (!trimmed.includes("|") && !trimmed.includes("-")) {
    return false;
  }
  const cells = splitTableCells(trimmed);
  return cells.length > 0 && cells.every((c) => /^:?-{3,}:?$/.test(c));
}

function parsePlainTextBlocks(rawText: string): MarkdownBlock[] {
  const blocks: MarkdownBlock[] = [];
  const lines = rawText.replace(/\r\n/g, "\n").split("\n");
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // Horizontal rule
    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      blocks.push({ kind: "hr" });
      i += 1;
      continue;
    }

    // Headings # .. ####
    const headingMatch = /^(#{1,4})\s+(.+)$/.exec(trimmed);
    if (headingMatch) {
      const level = headingMatch[1].length as 1 | 2 | 3 | 4;
      blocks.push({ kind: "heading", level, text: headingMatch[2].trim() });
      i += 1;
      continue;
    }

    // Blockquote > ...
    if (trimmed.startsWith(">")) {
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i += 1;
      }
      blocks.push({ kind: "blockquote", text: quoteLines.join("\n") });
      continue;
    }

    // GFM table
    if (
      line.includes("|") &&
      i + 1 < lines.length &&
      isTableSeparatorLine(lines[i + 1])
    ) {
      const headers = splitTableCells(line);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim() !== "") {
        const row = splitTableCells(lines[i]);
        while (row.length < headers.length) {
          row.push("");
        }
        rows.push(row.slice(0, headers.length));
        i += 1;
      }
      blocks.push({ kind: "table", headers, rows });
      continue;
    }

    // Unordered list
    if (/^[-*+]\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^[-*+]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*+]\s+/, ""));
        i += 1;
      }
      blocks.push({ kind: "unordered-list", items });
      continue;
    }

    // Ordered list
    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+\.\s+/, ""));
        i += 1;
      }
      blocks.push({ kind: "ordered-list", items });
      continue;
    }

    // Paragraph (coalesce contiguous plain lines until blank/structural line)
    const paraLines: string[] = [];
    while (i < lines.length) {
      const cur = lines[i];
      const curTrim = cur.trim();
      if (
        !curTrim ||
        /^(?:-{3,}|\*{3,}|_{3,})$/.test(curTrim) ||
        /^(#{1,4})\s+/.test(curTrim) ||
        curTrim.startsWith(">") ||
        /^[-*+]\s+/.test(curTrim) ||
        /^\d+\.\s+/.test(curTrim) ||
        (cur.includes("|") && i + 1 < lines.length && isTableSeparatorLine(lines[i + 1]))
      ) {
        break;
      }
      paraLines.push(cur);
      i += 1;
    }
    if (paraLines.length > 0) {
      blocks.push({ kind: "paragraph", text: paraLines.join("\n") });
    }
  }

  return blocks;
}

export function parseMarkdownBlocks(raw: string): MarkdownBlock[] {
  const blocks: MarkdownBlock[] = [];
  const normalized = raw.replace(/\r\n/g, "\n");
  const fenceRegex = /```([A-Za-z0-9_+-]*)\n?([\s\S]*?)```/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null = fenceRegex.exec(normalized);

  while (match !== null) {
    if (match.index > lastIndex) {
      blocks.push(...parsePlainTextBlocks(normalized.slice(lastIndex, match.index)));
    }
    blocks.push({
      kind: "code",
      language: match[1] || "text",
      code: match[2].replace(/\n$/, ""),
    });
    lastIndex = match.index + match[0].length;
    match = fenceRegex.exec(normalized);
  }

  if (lastIndex < normalized.length) {
    blocks.push(...parsePlainTextBlocks(normalized.slice(lastIndex)));
  }

  return blocks.length > 0 ? blocks : [{ kind: "paragraph", text: raw }];
}

const KEYWORDS_BY_FAMILY: Record<string, ReadonlySet<string>> = {
  py: new Set([
    "def", "class", "return", "if", "elif", "else", "for", "while", "in",
    "import", "from", "as", "async", "await", "try", "except", "finally",
    "with", "raise", "yield", "True", "False", "None", "and", "or", "not", "is",
  ]),
  js: new Set([
    "const", "let", "var", "function", "return", "if", "else", "for", "while",
    "import", "from", "export", "default", "async", "await", "try", "catch",
    "finally", "throw", "type", "interface", "class", "extends", "true", "false",
    "null", "undefined", "new",
  ]),
  sql: new Set([
    "SELECT", "FROM", "WHERE", "JOIN", "INNER", "LEFT", "ON", "AND", "OR", "NOT",
    "IN", "IS", "NULL", "INSERT", "INTO", "VALUES", "UPDATE", "SET", "DELETE",
    "CREATE", "TABLE", "INDEX", "ORDER", "BY", "GROUP", "LIMIT", "AS", "DISTINCT",
    "select", "from", "where", "join", "inner", "left", "on", "and", "or", "not",
    "in", "is", "null", "insert", "into", "values", "update", "set", "delete",
    "create", "table", "index", "order", "by", "group", "limit", "as", "distinct",
  ]),
  json: new Set(["true", "false", "null"]),
  sh: new Set([
    "if", "then", "else", "fi", "for", "in", "do", "done", "export", "echo", "exit",
  ]),
};

function resolveLanguageFamily(language: string): string {
  const norm = language.trim().toLowerCase();
  if (norm === "python" || norm === "py") return "py";
  if (["ts", "tsx", "js", "jsx", "typescript", "javascript"].includes(norm)) return "js";
  if (norm === "sql" || norm === "postgres" || norm === "postgresql") return "sql";
  if (norm === "json" || norm === "jsonb") return "json";
  if (["bash", "sh", "zsh", "powershell", "ps1"].includes(norm)) return "sh";
  return "js";
}

export function tokenizeCode(code: string, language: string): CodeToken[] {
  const family = resolveLanguageFamily(language);
  const keywords = KEYWORDS_BY_FAMILY[family] ?? KEYWORDS_BY_FAMILY.js;
  const pattern =
    family === "py" || family === "sh"
      ? /(#[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][A-Za-z0-9_]*\b)/g
      : family === "sql"
        ? /(--[^\n]*|\/\*[\s\S]*?\*\/|'(?:''|[^'])*'|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][A-Za-z0-9_]*\b)/g
        : /(\/\/[^\n]*|\/\*[\s\S]*?\*\/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][A-Za-z0-9_]*\b)/g;

  const tokens: CodeToken[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null = pattern.exec(code);

  while (match !== null) {
    if (match.index > lastIndex) {
      tokens.push({ kind: "plain", value: code.slice(lastIndex, match.index) });
    }
    const lexeme = match[0];
    let kind: CodeTokenKind = "plain";
    if (lexeme.startsWith("#") || lexeme.startsWith("//") || lexeme.startsWith("/*") || lexeme.startsWith("--")) {
      kind = "comment";
    } else if (lexeme.startsWith('"') || lexeme.startsWith("'") || lexeme.startsWith("`")) {
      kind = "string";
    } else if (/^\d/.test(lexeme)) {
      kind = "number";
    } else if (keywords.has(lexeme)) {
      kind = "keyword";
    } else if (/^[A-Z][A-Za-z0-9_]*$/.test(lexeme)) {
      kind = "type";
    }
    tokens.push({ kind, value: lexeme });
    lastIndex = match.index + lexeme.length;
    match = pattern.exec(code);
  }

  if (lastIndex < code.length) {
    tokens.push({ kind: "plain", value: code.slice(lastIndex) });
  }
  return tokens;
}
