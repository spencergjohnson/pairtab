import { useRef, type ChangeEvent } from "react";
import type { StagedFile } from "../api";
import { fmtBytes } from "../format";
import Popover from "./Popover";

type Props = {
  disabled?: boolean;
  connected?: boolean;
  files: StagedFile[];
  chooserPending?: boolean;
  busy?: boolean;
  onOpen?: () => void;
  onPaste: () => void;
  onSelectFile: (files: File[]) => void;
  onAttach: (name: string) => void;
  onDelete: (name: string) => void;
};

export default function InsertPopover({
  disabled = false,
  connected = true,
  files,
  chooserPending = false,
  busy = false,
  onOpen,
  onPaste,
  onSelectFile,
  onAttach,
  onDelete,
}: Props) {
  const fileRef = useRef<HTMLInputElement>(null);

  function onPick(e: ChangeEvent<HTMLInputElement>) {
    const picked = Array.from(e.target.files || []);
    e.target.value = "";
    if (picked.length) onSelectFile(picked);
  }

  return (
    <Popover
      label={files.length ? `insert · ${files.length}` : "insert"}
      title="Paste text or attach files to the remote page"
      disabled={disabled}
      onOpen={onOpen}
      panelClassName="w-[min(20rem,calc(100vw-2rem))] space-y-2"
    >
      <div className="flex flex-col gap-1">
        <button
          type="button"
          className="btn-toolbar w-full"
          disabled={!connected || busy}
          onClick={onPaste}
          title="Paste into remote (or Ctrl/Cmd+V on the VNC screen)"
        >
          paste
        </button>
        <button
          type="button"
          className="btn-toolbar w-full"
          disabled={!connected || busy}
          onClick={() => fileRef.current?.click()}
        >
          {busy ? "working…" : "select files"}
        </button>
        <input
          ref={fileRef}
          type="file"
          multiple
          accept=".csv,text/csv,.tsv,.txt,.xlsx,.xls,.pdf,.json,application/pdf"
          className="hidden"
          onChange={onPick}
        />
      </div>
      {chooserPending ? (
        <p className="text-[11px] text-amber-300/90 px-0.5">Site file dialog intercepted — click a file to attach</p>
      ) : files.length ? (
        <p className="text-[11px] text-slate-500 px-0.5">If the site did not update, click its upload box</p>
      ) : null}
      {files.length ? (
        <ul className="border-t border-border pt-1 space-y-0.5 max-h-40 overflow-auto">
          {files.map((f) => (
            <li key={f.name} className="flex items-center gap-1 text-xs font-mono">
              <button
                type="button"
                className="min-w-0 flex-1 text-left truncate text-slate-200 hover:text-accent disabled:opacity-50"
                disabled={!connected || busy}
                title={chooserPending ? `use ${f.name}` : `attach ${f.name}`}
                onClick={() => onAttach(f.name)}
              >
                {f.name}
                <span className="text-slate-500 ml-1">{fmtBytes(f.size)}</span>
              </button>
              <button
                type="button"
                className="shrink-0 px-1 text-slate-500 hover:text-red-300"
                title={`delete ${f.name}`}
                disabled={busy}
                onClick={() => onDelete(f.name)}
              >
                ×
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-[11px] text-slate-500 px-0.5">No files loaded</p>
      )}
    </Popover>
  );
}
