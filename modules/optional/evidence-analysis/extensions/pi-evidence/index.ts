import { fileURLToPath } from 'node:url';
import { Type } from 'typebox';
import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';

const script = fileURLToPath(new URL('../../scripts/analyze.py', import.meta.url));
const file = Type.String({ minLength: 1, maxLength: 512, description: 'Workspace-relative CSV path, using /.' });
const column = Type.String({ minLength: 1, maxLength: 128 });
const tools = [
  {
    name: 'inspect_table', label: '检查 CSV',
    description: 'Inspect column names, missing counts and sample rows before a CSV query.',
    parameters: Type.Object({ file }, { additionalProperties: false }),
  },
  {
    name: 'analyze_table', label: '统计 CSV 并保存依据',
    description: 'Aggregate a CSV with exact text filters (AND). Count rows or specify a numeric column for sum, avg, min or max. Save a reproducible result.',
    parameters: Type.Object({
      file,
      operation: Type.Union(['count', 'sum', 'avg', 'min', 'max'].map(value => Type.Literal(value))),
      column: Type.Optional(column),
      groupBy: Type.Optional(column),
      filters: Type.Optional(Type.Array(Type.Object({
        column, value: Type.String({ maxLength: 256 }),
      }, { additionalProperties: false }), { maxItems: 16 })),
    }, { additionalProperties: false }),
  },
  {
    name: 'verify_evidence', label: '复算核验',
    description: 'Recompute a saved CSV query and check its source, result and report against the original evidence ID.',
    parameters: Type.Object({ evidenceId: Type.String({ pattern: '^ev_[a-f0-9]{64}$' }) }, { additionalProperties: false }),
  },
];

export default function evidenceAnalysis(pi: ExtensionAPI) {
  for (const tool of tools) pi.registerTool<typeof tool.parameters>({
    ...tool,
    async execute(_id, input, signal, _update, ctx) {
      const python = process.env.TAU_PYTHON_COMMAND;
      if (!python) throw new Error('未配置 TransportX Python 运行时。');
      const result = await pi.exec(python, ['-I', '-B', '-X', 'utf8', script, tool.name, JSON.stringify(input)],
        { cwd: ctx.cwd, signal, timeout: 30_000 });
      if (result.killed) throw new Error('操作已取消或超时。');
      if (result.code !== 0) throw new Error(result.stderr.trim() || '数据取证分析失败。');
      const details = JSON.parse(result.stdout);
      return { content: [{ type: 'text', text: JSON.stringify(details) }], details };
    },
  });
}
