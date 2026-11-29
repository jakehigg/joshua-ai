// How big a file is, in the words a person reads on a chip.
//
// The chip of a PDF, of a text file, and of a photo that is not shown names
// the file and its size, so the person knows what they attached and what the
// message carries. Under a kilobyte the count is bytes, under a megabyte it
// is whole kilobytes, and above that one decimal of a megabyte.

const KB = 1024;
const MB = 1024 * 1024;

export function fileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < KB) return `${Math.round(bytes)} B`;
  if (bytes < MB) return `${Math.round(bytes / KB)} KB`;
  return `${(bytes / MB).toFixed(1)} MB`;
}
