// Deep imports are rejected; the package only exports the bare specifier.

declare module "@novnc/novnc" {
  export interface RFBOptions {
    credentials?: { username?: string; password?: string; target?: string };
    repeaterID?: string;
    shared?: boolean;
    wsProtocols?: string[] | string;
  }

  export interface RFBDisconnectDetail {
    clean?: boolean;
    reason?: string;
  }

  export type RFBEventName =
    | "connect"
    | "disconnect"
    | "credentialsrequired"
    | "securityfailure"
    | "clipboard"
    | "bell"
    | "desktopname"
    | "capabilities"
    | "serververification";

  export default class RFB extends EventTarget {
    constructor(
      target: HTMLElement,
      url: string | URL,
      options?: RFBOptions,
    );

    viewOnly: boolean;
    focusOnClick: boolean;
    clipViewport: boolean;
    dragViewport: boolean;
    scaleViewport: boolean;
    resizeSession: boolean;
    showDotCursor: boolean;
    background: string;
    qualityLevel: number;
    compressionLevel: number;

    disconnect(): void;
    sendCredentials(creds: RFBOptions["credentials"]): void;
    sendKey(keysym: number, code?: string, down?: boolean): void;
    sendCtrlAltDel(): void;
    focus(options?: FocusOptions): void;
    blur(): void;
    machineShutdown(): void;
    machineReboot(): void;
    machineReset(): void;
    clipboardPasteFrom(text: string): void;

    addEventListener<K extends RFBEventName>(
      type: K,
      listener: (event: CustomEvent<any>) => void,
      options?: boolean | AddEventListenerOptions,
    ): void;
    removeEventListener<K extends RFBEventName>(
      type: K,
      listener: (event: CustomEvent<any>) => void,
      options?: boolean | EventListenerOptions,
    ): void;
  }
}
