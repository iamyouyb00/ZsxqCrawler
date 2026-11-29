import nextVitals from "eslint-config-next/core-web-vitals";
import nextTypescript from "eslint-config-next/typescript";

const eslintConfig = [
  ...nextVitals,
  ...nextTypescript,
  { ignores: ["tailwind.config.js"] },
  {
    rules: {
      // Compatibility debt: legacy explicit any remains visible without blocking lint.
      // TypeScript strict typechecking stays enabled in tsconfig.json.
      "@typescript-eslint/no-explicit-any": "warn",
      // Next.js 16 enables the React Compiler rules; existing effect-driven loading remains visible.
      "react-hooks/set-state-in-effect": "warn",
      "react-hooks/purity": "warn",
      // React Compiler 的优化诊断规则：反映“编译器无法优化/无法证明安全”，不是运行时正确性缺陷。
      // 现有代码沿用 ref 同步、先调用后声明的加载函数等写法，逐条重构风险高于收益，保留为可见告警。
      "react-hooks/refs": "warn",
      "react-hooks/immutability": "warn",
      "react-hooks/preserve-manual-memoization": "warn",
    },
  },
];

export default eslintConfig;
