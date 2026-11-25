import {
  Activity, ArrowLeft, ArrowRight, Ban, BookOpen, Box, Check, ChevronDown, ChevronLeft, ChevronRight, CircleCheck,
  CircleDashed, CircleDot, CirclePause, CircleQuestionMark, CircleX, Clock, Columns2, Command, Copy, Cpu, Diamond,
  Download, ExternalLink, Eye, FileText, FileUp, FlaskConical, Focus, Funnel, GitBranch, Hash, Info, Keyboard, Layers,
  LayoutDashboard, ListChecks, LoaderCircle, Maximize2, Menu, MessageCircleQuestionMark, Minimize2, Monitor, Moon,
  Orbit, PanelLeftClose, PanelLeftOpen, Play, Presentation, Quote, RotateCcw, ScanSearch, Search, Settings2,
  ShieldCheck, ShieldExclamationPoint, ShieldQuestionMark, SkipForward, Sparkles, Square, Sun, Target,
  TrendingUp, TriangleExclamationPoint, Waypoints, X, type LucideIcon,
} from "lucide-react";

const ICONS: Record<string, LucideIcon> = {
  home: LayoutDashboard, doc: FileUp, list: ListChecks, search: ScanSearch, graph: Waypoints,
  question: MessageCircleQuestionMark, report: FileText, bench: FlaskConical, coin: TrendingUp, pulse: Activity,
  menu: Menu, settings: Settings2, command: Command, find: Search, sun: Sun, moon: Moon, system: Monitor,
  next: ChevronRight, prev: ChevronLeft, down: ChevronDown, copy: Copy, expand: Maximize2, shrink: Minimize2,
  reset: RotateCcw, focus: Focus, external: ExternalLink, check: Check, close: X, alert: TriangleExclamationPoint,
  confirmed: ShieldCheck, candidate: ShieldQuestionMark, risk: ShieldExclamationPoint, rejected: Ban,
  pending: CircleDashed, running: LoaderCircle, done: CircleCheck, failed: CircleX, skipped: SkipForward,
  cancelled: CirclePause, unknown: CircleQuestionMark, clock: Clock, info: Info, box: Box, square: Square,
  orbit: Orbit, split: Columns2, cpu: Cpu, hub: Diamond, download: Download, eye: Eye, filter: Funnel,
  branch: GitBranch, hash: Hash, keyboard: Keyboard, layers: Layers, collapse: PanelLeftClose, uncollapse: PanelLeftOpen,
  play: Play, present: Presentation, quote: Quote, spark: Sparkles, target: Target, dot: CircleDot, book: BookOpen,
  back: ArrowLeft, forward: ArrowRight,
};

export function Icon({ name, size = 18, className, label }: { name: string; size?: number; className?: string; label?: string }) {
  const Glyph = ICONS[name] ?? CircleDot;
  return (
    <Glyph
      className={"icon" + (className ? " " + className : "")}
      width={size}
      height={size}
      strokeWidth={1.75}
      aria-hidden={label ? undefined : true}
      aria-label={label}
      role={label ? "img" : undefined}
      focusable="false"
    />
  );
}

/** The ReqSentinel mark: a shield whose inner lines are requirements, one of them under the sentinel's scan line. */
export function Logo({ size = 34 }: { size?: number }) {
  return (
    <svg className="logo" width={size} height={size} viewBox="0 0 40 40" aria-hidden="true" focusable="false">
      <defs>
        <linearGradient id="rs-logo-g" x1="6" y1="4" x2="34" y2="36" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#3cc3dc" />
          <stop offset="1" stopColor="#2fb38f" />
        </linearGradient>
      </defs>
      <rect x="0.5" y="0.5" width="39" height="39" rx="10" className="logo-tile" />
      <path d="M20 6.5 31 10.6v8.1c0 7.1-4.6 12.6-11 14.8-6.4-2.2-11-7.7-11-14.8v-8.1Z" fill="none" stroke="url(#rs-logo-g)" strokeWidth="2.2" strokeLinejoin="round" />
      <path d="M14.5 15.5h11M14.5 20h7.5M14.5 24.5h9" stroke="currentColor" strokeWidth="2" strokeLinecap="round" opacity="0.55" />
      <path d="M12.2 20h15.6" stroke="url(#rs-logo-g)" strokeWidth="2.4" strokeLinecap="round" />
      <circle cx="27.8" cy="20" r="2.3" fill="url(#rs-logo-g)" />
    </svg>
  );
}
