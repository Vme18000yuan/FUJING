import { useId } from "react";
import { ChevronDown } from "lucide-react";

const engines = [
  ["伏镜·识微", "Agent 指纹识别引擎"],
  ["伏镜·观弈", "Agent 行为基因引擎"],
  ["伏镜·幻阵", "自适应欺骗引擎"],
  ["伏镜·循迹", "跨会话关联溯源引擎"],
  ["伏镜·天工", "Agent 安全实验室"],
] as const;

export function Brand() {
  const id = useId();
  return (
    <>
      <button
        className="brand brand-mark"
        popoverTarget={id}
        aria-label="伏镜 FUJING，查看五大核心引擎"
      >
        伏镜 <span lang="en">FUJING</span>
        <ChevronDown size={12} aria-hidden="true" />
      </button>
      <section
        className="brand-engines"
        popover="auto"
        id={id}
        aria-label="五大核心引擎"
      >
        <h2>五大核心引擎</h2>
        <dl>
          {engines.map(([name, purpose]) => (
            <div key={name}>
              <dt>{name}</dt>
              <dd>{purpose}</dd>
            </div>
          ))}
        </dl>
      </section>
    </>
  );
}
