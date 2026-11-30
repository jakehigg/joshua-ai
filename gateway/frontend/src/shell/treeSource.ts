/**
 * Where the tree of the wiki comes from: one folder at a time.
 *
 * `GET /api/v1/wiki/tree` answers one folder with one level of its children,
 * so the app reads the folder a person opens and no answer grows with the
 * wiki. The answer carries an `ETag`, so a reload of the page gets 304 from
 * the browser's own cache and no body.
 *
 * The whole tree is still one call away: with `WHOLE_TREE` true `readNode`
 * asks for the subtree (`?depth=all`), every folder arrives with its
 * children, and `heldChildren` says that the tree needs no further read. This
 * module is the one place that choice lives, so the tree of the app does not
 * know which mode it draws.
 */

import { getJson } from "../api/client";

/** One node of `GET /api/v1/wiki/tree`: a folder, or a page with no child. */
export interface TreeNode {
  title: string;
  rel: string;
  url: string;
  count: number;
  children: TreeNode[];
}

/**
 * True to read the whole wiki in one answer, false to read one folder at a
 * time. It is the one switch between the two modes.
 */
export const WHOLE_TREE: boolean = false;

/** Reads the folder at `rel`, `""` for the root of the wiki. */
export function readNode(rel: string): Promise<TreeNode> {
  const query = new URLSearchParams();
  if (rel !== "") {
    query.set("path", rel);
  }
  if (WHOLE_TREE) {
    query.set("depth", "all");
  }
  const tail = query.toString();
  return getJson<TreeNode>(tail === "" ? "/wiki/tree" : `/wiki/tree?${tail}`);
}

/**
 * The children this node already carries, or null when they need a read of
 * their own. Every folder carries its children in the whole-tree mode; in the
 * lazy mode only the folder that was read does.
 */
export function heldChildren(node: TreeNode): TreeNode[] | null {
  return WHOLE_TREE ? node.children : null;
}
