import { useEffect, type ReactNode } from "react";

type Props = {
  label: string;
  onClose: () => void;

  className: string;
  children: ReactNode;
};


export default function Modal({ label, onClose, className, children }: Props) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div className="modal-backdrop p-4" onClick={(e) => e.target === e.currentTarget && onClose()} role="presentation">
      <div className={`modal-panel ${className}`} role="dialog" aria-modal="true" aria-label={label}>
        {children}
      </div>
    </div>
  );
}
