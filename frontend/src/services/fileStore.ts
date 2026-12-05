/**
 * fileStore.ts – IndexedDB-backed PDF file persistence.
 *
 * Stores File objects across page navigations and browser restarts.
 * This allows the AI Analysis detail page to auto-trigger ML prediction
 * using the originally uploaded PDF without requiring a second upload.
 *
 * Storage: IndexedDB (browser-local, not sent to any server).
 * Limit: ~50–100 MB per origin (browser-dependent).
 */

const DB_NAME    = 'cm_file_store_v1';
const STORE_NAME = 'pdf_files';
const DB_VERSION = 1;

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      req.result.createObjectStore(STORE_NAME);
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror   = () => reject(req.error);
  });
}

export const fileStore = {
  /** Save a File to IndexedDB under the given case id. */
  async save(caseId: string, file: File): Promise<void> {
    try {
      const db  = await openDb();
      const tx  = db.transaction(STORE_NAME, 'readwrite');
      const req = tx.objectStore(STORE_NAME).put(file, caseId);
      await new Promise<void>((res, rej) => {
        req.onsuccess = () => res();
        req.onerror   = () => rej(req.error);
      });
      db.close();
    } catch (e) {
      console.warn('[fileStore] save failed:', e);
    }
  },

  /** Retrieve a saved File, or null if not found. */
  async get(caseId: string): Promise<File | null> {
    try {
      const db  = await openDb();
      const tx  = db.transaction(STORE_NAME, 'readonly');
      const req = tx.objectStore(STORE_NAME).get(caseId);
      const file = await new Promise<File | null>((res, rej) => {
        req.onsuccess = () => res((req.result as File) ?? null);
        req.onerror   = () => rej(req.error);
      });
      db.close();
      return file;
    } catch {
      return null;
    }
  },

  /** Delete a stored file (e.g. when the case record is removed). */
  async delete(caseId: string): Promise<void> {
    try {
      const db  = await openDb();
      const tx  = db.transaction(STORE_NAME, 'readwrite');
      tx.objectStore(STORE_NAME).delete(caseId);
      db.close();
    } catch {
      // ignore
    }
  },
};
