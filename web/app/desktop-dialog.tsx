"use client";
import {
  createContext,
  useContext,
  useEffect,
  useRef,
  type ReactNode,
} from "react";
import { X } from "lucide-react";

export const DesktopNotice = createContext("");

export function Dialog({
  title,
  close,
  children,
  wide = false,
  closeButton = true,
}: {
  title: string;
  close: () => void;
  children: ReactNode;
  wide?: boolean;
  closeButton?: boolean;
}) {
  const notice = useContext(DesktopNotice);
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current;
    d?.showModal();
    return () => d?.close();
  }, []);
  return (
    <dialog
      ref={ref}
      className={"desktop-dialog" + (wide ? " wide" : "")}
      aria-label={title}
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
      onClick={(event) => {
        if (event.target === ref.current) {
          const r = ref.current!.getBoundingClientRect();
          if (
            event.clientX < r.left ||
            event.clientX > r.right ||
            event.clientY < r.top ||
            event.clientY > r.bottom
          )
            close();
        }
      }}
    >
      <header>
        <h2>{title}</h2>
        {closeButton && (
          <button
            type="button"
            className="icon"
            aria-label="关闭"
            onClick={close}
          >
            <X size={17} />
          </button>
        )}
      </header>
      {notice && <p role="alert">{notice}</p>}
      {children}
    </dialog>
  );
}
