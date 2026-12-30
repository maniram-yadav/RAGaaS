import { withSessionRenewal } from "./apiFetch";

/**
 * Posts a form like `apiFetch` does, but reports upload progress, which `fetch`
 * cannot. `onProgress` gets the share of the request sent, from 0 to 1. It
 * starts again if the session has to be renewed, and the server may still need
 * a while after it reaches 1.
 */
export function apiUpload(
  path: `/${string}`,
  body: FormData,
  onProgress: (fraction: number) => void,
): Promise<Response> {
  return withSessionRenewal(() => send(`/api/backend${path}`, body, onProgress));
}

function send(url: string, body: FormData, onProgress: (fraction: number) => void) {
  return new Promise<Response>((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(event.loaded / event.total);
    };
    request.onload = () =>
      resolve(
        new Response(request.responseText || null, {
          status: request.status,
          headers: { "Content-Type": request.getResponseHeader("Content-Type") ?? "" },
        }),
      );
    // The error `fetch` rejects with when there is no response.
    request.onerror = () => reject(new TypeError("Upload failed"));
    request.open("POST", url);
    request.send(body);
  });
}
