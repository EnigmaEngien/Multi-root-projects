export default async function registerMultiRootSurface(surfaces) {
  surfaces.registerSurface({
    id: "multi-root-projects",
    title: "Multi-Root",
    icon: "account_tree",
    order: 35,
    modalPath: "/plugins/multi_root_projects/webui/main.html",
  });
}