import { STAGE_STATE_ICON, STAGE_STATE_LABEL, type StageView } from "./analytics";
import { Icon } from "./icons";
import { fmtNum, fmtSec } from "./labels";

/**
 * The eight analysis stages as a vertical stepper. `source` says where the states come from: a live job's events
 * ("live") or a saved result ("saved", a historical record, never shown as if it were happening now).
 */
export function StagePipeline({ stages, source, testId }: { stages: StageView[]; source: "live" | "saved"; testId?: string }) {
  return (
    <ol className="pipeline" aria-label="Этапы анализа" data-testid={testId} data-source={source}>
      {stages.map((s, i) => (
        <li key={s.key} className={"pstep st-" + s.state} data-stage={s.key} data-state={s.state}>
          <span className="pnode" aria-hidden="true"><Icon name={STAGE_STATE_ICON[s.state]} size={16} /></span>
          <div className="pbody">
            <div className="ptitle">
              <span className="muted num">{i + 1}.</span> {s.title}
              <span className={"badge xs-badge st-badge-" + s.state}>{STAGE_STATE_LABEL[s.state]}</span>
            </div>
            <div className="pdetail">{s.detail}</div>
          </div>
          <div className="pmeta">
            {s.calls ? (
              <>
                <div>{fmtNum(s.calls.attempts)} попыт.{s.calls.failed ? " · сбоев " + fmtNum(s.calls.failed) : ""}</div>
                <div>{fmtSec(s.calls.duration)}</div>
                <div>{s.calls.tokens === null ? "токены —" : fmtNum(s.calls.tokens) + " ток."}</div>
              </>
            ) : null}
          </div>
        </li>
      ))}
    </ol>
  );
}
