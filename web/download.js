'use strict';

async function downloadWorkbook(url, filename, signal) {
  const response = await annotator.fetch(url, {cache: 'no-store', signal});
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const error = new Error(body.error || '导出失败，请重试。');
    error.status = response.status;
    throw error;
  }
  const file = await response.blob();
  if (signal?.aborted) return;
  const link = document.createElement('a');
  link.href = URL.createObjectURL(file);
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
