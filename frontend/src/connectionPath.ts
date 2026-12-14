export type ConnectionHop = {
  role: string;
  label: string;
  detail?: string;
};

export type ConnectionPath = {
  hops: ConnectionHop[];
  summary: string;
  proxy?: string | null;
  local_proxy_port?: number | null;
};
