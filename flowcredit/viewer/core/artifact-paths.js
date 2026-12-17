/* A final Git deletion supersedes earlier writes and result metadata.
   Keep it in the diff, but never offer it as an openable artifact. */
export function artifactPathFilter(project) {
  const changes = Array.isArray(project?.filesChanged) ? project.filesChanged : [];
  const key = path => String(path).replace(/^(?:\.\/)+/, "");
  const deleted = new Set(changes.filter(file => file?.status === "D").map(file => key(file.path)));
  return file => !!file?.path && file.status !== "D" && !deleted.has(key(file.path));
}
