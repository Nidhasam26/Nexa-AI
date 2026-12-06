export interface PageResponse<ItemT> {
  items: ItemT[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface StructuredErrorDetail {
  code?: string;
  message?: string;
  details?: Record<string, unknown> | unknown[];
}

export interface StructuredErrorBody {
  error?: StructuredErrorDetail;
  request_id?: string | null;
}
