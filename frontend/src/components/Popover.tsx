import { useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { usePortalPopover } from "./network/usePortalPopover";

type Props = {
  label: ReactNode;
  title?: string;
  ariaLabel?: string;
  disabled?: boolean;

  className?: string;

  panelClassName: string;
  onOpen?: () => void;
  children: ReactNode;
};


export default function Popover({
  label,
  title,
  ariaLabel,
  disabled = false,
  className = "btn-toolbar",
  panelClassName,
  onOpen,
  children,
}: Props) {
  const [open, setOpen] = useState(false);
  const { rootRef, panelRef, pos } = usePortalPopover(open, () => setOpen(false));

  return (
    <div ref={rootRef} className="relative inline-flex">
      <button
        type="button"
        disabled={disabled}
        aria-expanded={open}
        aria-label={ariaLabel}
        title={title}
        onClick={() => {
          if (!open) onOpen?.();
          setOpen((o) => !o);
        }}
        className={`${className}${open ? " btn-toolbar-active" : ""}`}
      >
        {label}
      </button>
      {open && pos
        ? createPortal(
            <div
              ref={panelRef}
              className={`fixed z-50 border border-border rounded bg-bg shadow-lg p-2 ${panelClassName}`}
              style={{ top: pos.top, right: pos.right }}
            >
              {children}
            </div>,
            document.body,
          )
        : null}
    </div>
  );
}
