// Source: awesome-ui v3.19.0 llms.txt #0
import React from "react";

// Icon geometry follows the Tabler Icons visual conventions (MIT licensed): https://github.com/tabler/tabler-icons

export type UiIconName =
  | "alert-triangle" | "arrow-down" | "arrow-left" | "arrow-right" | "arrow-up" | "check"
  | "check-circle" | "chevron-down" | "chevron-left" | "chevron-right" | "chevron-up"
  | "circle-x" | "clock" | "code" | "copy" | "cpu" | "eye" | "external-link" | "globe"
  | "git-branch" | "image" | "layers" | "lock" | "loader" | "minus" | "moon"
  | "monitor" | "paperclip" | "plus" | "refresh" | "search" | "sliders" | "sparkles" | "square" | "sun"
  | "terminal" | "thumbs-down" | "thumbs-up" | "tool" | "user" | "x" | "zap"
  | "trending-up" | "trending-down" | "filter" | "more-horizontal" | "trash" | "mail"
  | "settings" | "users" | "bell" | "calendar" | "upload" | "send" | "star" | "info" | "credit-card"
  | "mic"
  | "download" | "home" | "shield" | "key" | "log-out" | "log-in" | "qr-code" | "menu"
  | "activity" | "file-text" | "history" | "smartphone"
  | "list" | "layout-grid" | "check-square" | "book-open" | "play" | "pause";

const paths: Record<UiIconName, React.ReactNode> = {
  "alert-triangle": <><path d="M12 9v4" /><path d="M12 17h.01" /><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0Z" /></>,
  "arrow-down": <path d="m6 9 6 6 6-6" />, "arrow-left": <path d="m15 6-6 6 6 6" />,
  "arrow-right": <path d="m9 6 6 6-6 6" />, "arrow-up": <path d="m6 15 6-6 6 6" />,
  check: <path d="m5 12 4 4L19 6" />, "check-circle": <><circle cx="12" cy="12" r="9" /><path d="m8 12 2.5 2.5L16 9" /></>,
  "chevron-down": <path d="m6 9 6 6 6-6" />, "chevron-left": <path d="m14 6-6 6 6 6" />, "chevron-right": <path d="m10 6 6 6-6 6" />,
  "chevron-up": <path d="m6 15 6-6 6 6" />,
  "circle-x": <><circle cx="12" cy="12" r="9" /><path d="m9 9 6 6m0-6-6 6" /></>,
  clock: <><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 3" /></>,
  code: <><path d="m8 9-3 3 3 3m8-6 3 3-3 3" /><path d="m14 5-4 14" /></>,
  copy: <><rect x="8" y="8" width="11" height="11" rx="2" /><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2" /></>,
  cpu: <><rect x="5" y="5" width="14" height="14" rx="2" /><path d="M9 9h6v6H9zM9 1v4m6-4v4M9 19v4m6-4v4M1 9h4m-4 6h4M19 9h4m-4 6h4" /></>,
  eye: <><path d="M2.5 12s3.5-6 9.5-6 9.5 6 9.5 6-3.5 6-9.5 6-9.5-6-9.5-6Z" /><circle cx="12" cy="12" r="2.5" /></>,
  "external-link": <><path d="M14 5h5v5M19 5l-8 8" /><path d="M19 14v3a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h3" /></>,
  globe: <><circle cx="12" cy="12" r="9" /><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18" /></>,
  "git-branch": <><path d="M6 3v12a3 3 0 0 0 3 3h6a3 3 0 0 0 3-3V9" /><circle cx="6" cy="3" r="2" /><circle cx="18" cy="7" r="2" /><circle cx="12" cy="18" r="2" /></>,
  image: <><rect x="3" y="4" width="18" height="16" rx="2" /><circle cx="8.5" cy="9" r="1.5" /><path d="m21 15-4-4L5 20" /></>,
  layers: <path d="m12 3 9 5-9 5-9-5 9-5Zm-9 9 9 5 9-5m-18 4 9 5 9-5" />, lock: <><rect x="5" y="10" width="14" height="11" rx="2" /><path d="M8 10V7a4 4 0 0 1 8 0v3" /></>,
  loader: <><path d="M12 3v3m0 12v3M3 12h3m12 0h3M5.6 5.6l2.1 2.1m8.6 8.6 2.1 2.1m0-12.8-2.1 2.1m-8.6 8.6-2.1 2.1" /></>,
  minus: <path d="M5 12h14" />,
  moon: <path d="M20 15.5A8 8 0 0 1 8.5 4 8 8 0 1 0 20 15.5Z" />, monitor: <><rect x="3" y="4" width="18" height="13" rx="2" /><path d="M8 21h8m-4-4v4" /></>,
  paperclip: <path d="m20 11-7.5 7.5a5 5 0 0 1-7-7L13 4a3.5 3.5 0 0 1 5 5l-7.5 7.5a2 2 0 0 1-3-3L14 7" />,
  plus: <path d="M12 5v14M5 12h14" />,
  refresh: <><path d="M20 11a8 8 0 0 0-14.5-4L3 10m0-5v5h5M4 13a8 8 0 0 0 14.5 4L21 14m0 5v-5h-5" /></>,
  search: <><circle cx="10" cy="10" r="7" /><path d="m21 21-6-6" /></>,
  sliders: <path d="M4 8h4m4 0h8M4 16h8m4 0h4M8 6v4m8 4v4" />,
  sparkles: <><path d="m12 3-1.2 4.8L6 9l4.8 1.2L12 15l1.2-4.8L18 9l-4.8-1.2L12 3Z" /><path d="m19 15-.6 2.4L16 18l2.4.6L19 21l.6-2.4L22 18l-2.4-.6L19 15Z" /></>,
  square: <rect x="6" y="6" width="12" height="12" rx="1" />, sun: <><circle cx="12" cy="12" r="4" /><path d="M12 2v2m0 16v2M2 12h2m16 0h2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4m0-14.2-1.4 1.4M6.3 17.7l-1.4 1.4" /></>,
  terminal: <path d="m4 17 6-6-6-6m8 14h8" />,
  "thumbs-down": <path d="M7 10v10H5a2 2 0 0 1-2-2v-6a2 2 0 0 1 2-2h2Zm0 0 3-7a2 2 0 0 1 2 2v3h6a2 2 0 0 1 2 2l-1 7a2 2 0 0 1-2 2h-7l-3-3" />, "thumbs-up": <path d="M7 14V4a2 2 0 0 1 2-2h2l1 6h6a2 2 0 0 1 2 2l-1 7a2 2 0 0 1-2 2H9l-2-3H5a2 2 0 0 1-2-2v-6a2 2 0 0 1 2-2h2" />,
  tool: <><path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L4 17l3 3 5.3-5.3a4 4 0 0 0 5.4-5.4l-2.2 2.2-2.7-.7-.7-2.7 2.2-2.2Z" /></>,
  user: <><path d="M8 7a4 4 0 1 0 8 0 4 4 0 0 0-8 0" /><path d="M6 21v-2a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v2" /></>,
  x: <path d="m6 6 12 12M18 6 6 18" />,
  zap: <path d="M13 3 4 14h7l-1 7 9-11h-7l1-7Z" />,
  "trending-up": <><path d="m3 17 6-6 4 4 8-8" /><path d="M14 7h7v7" /></>,
  "trending-down": <><path d="m3 7 6 6 4-4 8 8" /><path d="M14 17h7v-7" /></>,
  filter: <path d="M4 4h16v2.2a2 2 0 0 1-.59 1.41L15 12v7l-6 2v-9L4.59 7.59A2 2 0 0 1 4 6.2V4Z" />,
  "more-horizontal": <><circle cx="5" cy="12" r="1" /><circle cx="12" cy="12" r="1" /><circle cx="19" cy="12" r="1" /></>,
  trash: <><path d="M4 7h16M10 11v6M14 11v6" /><path d="M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v3" /></>,
  mail: <><rect x="3" y="5" width="18" height="14" rx="2" /><path d="m3 7 9 6 9-6" /></>,
  settings: <><path d="M3 6h10m4 0h4M3 12h4m4 0h10M3 18h10m4 0h4" /><circle cx="15" cy="6" r="2" /><circle cx="9" cy="12" r="2" /><circle cx="15" cy="18" r="2" /></>,
  users: <><path d="M9 7a4 4 0 1 0 8 0 4 4 0 0 0-8 0" /><path d="M3 21v-2a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v2" /><path d="M16 3.1a4 4 0 0 1 0 7.8M21 21v-2a4 4 0 0 0-3-3.87" /></>,
  bell: <><path d="M10 5a2 2 0 1 1 4 0 7 7 0 0 1 4 6v3l1 2H5l1-2v-3a7 7 0 0 1 4-6Z" /><path d="M9 19a3 3 0 0 0 6 0" /></>,
  calendar: <><rect x="4" y="5" width="16" height="16" rx="2" /><path d="M16 3v4M8 3v4M4 11h16" /></>,
  upload: <><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" /><path d="m7 9 5-5 5 5M12 4v12" /></>,
  send: <><path d="m22 2-7 20-4-9-9-4 20-7Z" /><path d="M22 2 11 13" /></>,
  star: <path d="m12 3 2.7 5.6 6.1.9-4.4 4.3 1 6.1-5.4-2.9-5.4 2.9 1-6.1L3.2 9.5l6.1-.9L12 3Z" />,
  info: <><circle cx="12" cy="12" r="9" /><path d="M12 11v5M12 8h.01" /></>,
  "credit-card": <><rect x="3" y="5" width="18" height="14" rx="2" /><path d="M3 10h18" /></>,
  mic: <><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" /></>,
  download: <><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" /><path d="m7 11 5 5 5-5M12 4v12" /></>,
  home: <><path d="M5 12H3l9-9 9 9h-2" /><path d="M5 12v7a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-7" /><path d="M9 21v-6a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v6" /></>,
  shield: <path d="M12 3a12 12 0 0 0 8.5 3A12 12 0 0 1 12 21 12 12 0 0 1 3.5 6 12 12 0 0 0 12 3" />,
  key: <><path d="M16.555 3.843l3.602 3.602a2.877 2.877 0 0 1 0 4.069l-2.643 2.643a2.877 2.877 0 0 1-4.069 0l-.301-.301-6.558 6.558a2 2 0 0 1-1.239.578L5.172 21H4a1 1 0 0 1-.993-.883L3 20v-1.172a2 2 0 0 1 .467-1.284l.119-.13.414-.414h2v-2h2v-2l2.144-2.144-.301-.301a2.877 2.877 0 0 1 0-4.069l2.643-2.643a2.877 2.877 0 0 1 4.069 0z" /><path d="M15 9h.01" /></>,
  "log-out": <><path d="M14 8V6a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h7a2 2 0 0 0 2-2v-2" /><path d="M9 12h12l-3-3m0 6 3-3" /></>,
  "log-in": <><path d="M15 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h7a2 2 0 0 0 2-2v-2" /><path d="M21 12H8l3-3m0 6-3-3" /></>,
  "qr-code": <><rect x="4" y="4" width="6" height="6" rx="1" /><rect x="14" y="4" width="6" height="6" rx="1" /><rect x="4" y="14" width="6" height="6" rx="1" /><path d="M7 7h.01M17 7h.01M7 17h.01M14 14h3m3 0v3m-6 3h3m3 0h.01M14 17h.01" /></>,
  menu: <path d="M4 6h16M4 12h16M4 18h16" />,
  activity: <path d="M3 12h4l3 8 4-16 3 8h4" />,
  "file-text": <><path d="M14 3v4a1 1 0 0 0 1 1h4" /><path d="M17 21H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h7l5 5v11a2 2 0 0 1-2 2Z" /><path d="M9 9h1m-1 4h6m-6 4h6" /></>,
  history: <><path d="M12 8v4l2 2" /><path d="M3.05 11a9 9 0 1 1 .5 4m-.5 5v-5h5" /></>,
  smartphone: <><rect x="6" y="3" width="12" height="18" rx="2" /><path d="M11 4h2M12 17v.01" /></>,
  list: <><path d="M9 6h11M9 12h11M9 18h11" /><path d="M5 6v.01M5 12v.01M5 18v.01" /></>,
  "layout-grid": <><rect x="4" y="4" width="6" height="6" rx="1" /><rect x="14" y="4" width="6" height="6" rx="1" /><rect x="4" y="14" width="6" height="6" rx="1" /><rect x="14" y="14" width="6" height="6" rx="1" /></>,
  "check-square": <><path d="m9 11 3 3L20 6" /><path d="M20 12v6a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h9" /></>,
  "book-open": <><path d="M3 19a9 9 0 0 1 9 0 9 9 0 0 1 9 0" /><path d="M3 6a9 9 0 0 1 9 0 9 9 0 0 1 9 0" /><path d="M3 6v13M12 6v13M21 6v13" /></>,
  play: <path d="M7 4v16l13-8L7 4Z" />,
  pause: <><rect x="6" y="5" width="4" height="14" rx="1" /><rect x="14" y="5" width="4" height="14" rx="1" /></>
};

export interface UiIconProps extends React.SVGProps<SVGSVGElement> { name: UiIconName; size?: number | string; strokeWidth?: number; }
export const isUiIconName = (value: unknown): value is UiIconName =>
  typeof value === "string" && Object.prototype.hasOwnProperty.call(paths, value);
export const UiIcon = React.forwardRef<SVGSVGElement, UiIconProps>(({ name, size = 20, strokeWidth = 1.8, ...props }, ref) => (
  <svg ref={ref} width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={strokeWidth} strokeLinecap="round" strokeLinejoin="round" aria-hidden={props["aria-label"] ? undefined : true} {...props}>{paths[name]}</svg>
));
UiIcon.displayName = "UiIcon";

export const icon = (name: UiIconName) => (props: Omit<UiIconProps, "name">) => <UiIcon name={name} {...props} />;
export const AlertTriangle = icon("alert-triangle");
export const ArrowDown = icon("arrow-down");
export const ArrowLeft = icon("arrow-left");
export const ArrowRight = icon("arrow-right");
export const ArrowUp = icon("arrow-up");
export const Check = icon("check");
export const CheckCircle2 = icon("check-circle");
export const ChevronDown = icon("chevron-down");
export const ChevronLeft = icon("chevron-left");
export const ChevronRight = icon("chevron-right");
export const ChevronUp = icon("chevron-up");
export const CircleX = icon("circle-x");
export const Clock = icon("clock");
export const Code2 = icon("code");
export const Copy = icon("copy");
export const Cpu = icon("cpu");
export const Eye = icon("eye");
export const ExternalLink = icon("external-link");
export const Globe = icon("globe");
export const GitBranch = icon("git-branch");
export const ImageIcon = icon("image");
export const Layers = icon("layers");
export const Lock = icon("lock");
export const Loader2 = icon("loader");
export const Minus = icon("minus");
export const Moon = icon("moon");
export const Monitor = icon("monitor");
export const Paperclip = icon("paperclip");
export const Plus = icon("plus");
export const RotateCcw = icon("refresh");
export const Search = icon("search");
export const Sliders = icon("sliders");
export const Sparkles = icon("sparkles");
export const Square = icon("square");
export const Sun = icon("sun");
export const Terminal = icon("terminal");
export const ThumbsDown = icon("thumbs-down");
export const ThumbsUp = icon("thumbs-up");
export const User = icon("user");
export const Wrench = icon("tool");
export const X = icon("x");
export const XCircle = icon("circle-x");
export const Zap = icon("zap");
export const TrendingUp = icon("trending-up");
export const TrendingDown = icon("trending-down");
export const Filter = icon("filter");
export const MoreHorizontal = icon("more-horizontal");
export const Trash = icon("trash");
export const Mail = icon("mail");
export const Settings = icon("settings");
export const Users = icon("users");
export const Bell = icon("bell");
export const Calendar = icon("calendar");
export const Upload = icon("upload");
export const Send = icon("send");
export const Star = icon("star");
export const Info = icon("info");
export const CreditCard = icon("credit-card");
export const Mic = icon("mic");
export const Download = icon("download");
export const Home = icon("home");
export const Shield = icon("shield");
export const Key = icon("key");
export const LogOut = icon("log-out");
export const LogIn = icon("log-in");
export const QrCode = icon("qr-code");
export const Menu = icon("menu");
export const Activity = icon("activity");
export const FileText = icon("file-text");
export const History = icon("history");
export const Smartphone = icon("smartphone");
export const List = icon("list");
export const LayoutGrid = icon("layout-grid");
export const CheckSquare = icon("check-square");
export const BookOpen = icon("book-open");
