"""Command-line interface for RadiomicsViz (program name ``radiomicviz``)."""

from __future__ import annotations

from pathlib import Path

import click

from radiomicviz import __version__
CONTEXT_SETTINGS = {"help_option_names": ["-h", "--help"]}


class ViewerCommands(click.Group):
    """Reject historical scientific commands before parsing their options."""

    def parse_args(self, ctx, args):
        if args and args[0] in {
            "project", "segment", "lesions", "manifest", "whole", "voxelwise",
            "habitats", "habitat-features", "export",
        }:
            click.echo(
                "Radiomics computation moved to BrainMRIanalysis "
                "(AddtionalClusterScripts/legacy/radiomics_compute, reference only). "
                "Use 'radiomicviz view' to open existing results.",
                err=True,
            )
            ctx.exit(2)
        return super().parse_args(ctx, args)


@click.group(cls=ViewerCommands, name="radiomicviz", context_settings=CONTEXT_SETTINGS)
@click.version_option(__version__, "--version", prog_name="radiomicviz", message="%(prog)s %(version)s")
def main() -> None:
    """View images and recorded radiomics results."""


@main.command("view", context_settings=CONTEXT_SETTINGS)
@click.option(
    "--manifest",
    "manifest_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Canonical regions_manifest.csv of the output tree to open.",
)
@click.option("--image", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Open a 3D image or a 4D NIfTI sequence in the Multi viewer.")
@click.option("--dataset", type=click.Path(exists=True, file_okay=False, path_type=Path),
              help="Browse a published MRI DICOM Pipeline folder (default or BIDS layout).")
@click.option("--results", type=click.Path(exists=True, path_type=Path),
              help="Open a version 1 results bundle directory or its results.json.")
@click.option("--source-root", multiple=True, metavar="NAME=PATH",
              help="Bind an external source root for a results bundle. Repeat for multiple roots.")
@click.option("--mask", multiple=True, type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Binary mask overlay. Repeat to add more masks.")
@click.option("--labels", multiple=True, type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Integer label overlay. Repeat to add more label maps.")
@click.option("--map", "maps", multiple=True, type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Scalar map overlay. Repeat to add more maps; the Multi viewer starts with the first.")
@click.option("--simple", is_flag=True,
              help="With --image, open the plain page with one overlay at a time instead of the Multi viewer.")
@click.option(
    "--host",
    default="127.0.0.1",
    show_default=True,
    help="Interface to listen on. A non-loopback host also needs --allow-remote.",
)
@click.option(
    "--allow-remote",
    is_flag=True,
    help="Permit a non-loopback --host; anyone who can reach the port and has the URL can read the data.",
)
@click.option(
    "--port",
    type=click.IntRange(min=0, max=65535),
    default=0,
    show_default=True,
    help="Port to listen on; 0 picks a free port.",
)
@click.option("--no-browser", is_flag=True, help="Do not open a web browser (for remote sessions).")
@click.option(
    "--variant",
    default="b32",
    show_default=True,
    help="With --manifest, the protocol variant whose outputs are shown.",
)
@click.option(
    "--cache-mb",
    type=click.IntRange(min=16),
    default=512,
    show_default=True,
    help="Memory limit for volumes converted for display.",
)
@click.option(
    "--verify-integrity",
    is_flag=True,
    help="With --manifest, check the SHA-256 fingerprints of a region's files each time it is opened. "
         "--results always checks them.",
)
@click.option(
    "--blind",
    is_flag=True,
    help="Replace subject, session and region identifiers with pseudonyms and disable downloads.",
)
def view_command(
    manifest_path: Path | None,
    image: Path | None,
    dataset: Path | None,
    results: Path | None,
    source_root: tuple[str, ...],
    mask: tuple[Path, ...],
    labels: tuple[Path, ...],
    maps: tuple[Path, ...],
    simple: bool,
    host: str,
    allow_remote: bool,
    port: int,
    no_browser: bool,
    variant: str,
    cache_mb: int,
    verify_integrity: bool,
    blind: bool,
) -> None:
    """Open the viewer and choose local files from the File menu."""
    if sum(source is not None for source in (image, dataset, manifest_path, results)) > 1:
        raise click.UsageError("Choose exactly one of --image, --dataset, --results, or --manifest.")
    if image is None and (mask or labels or maps):
        raise click.UsageError("Overlay options require --image.")
    if image is None and simple:
        raise click.UsageError("--simple requires --image.")
    if source_root and results is None:
        raise click.UsageError("--source-root requires --results.")
    roots = {}
    for binding in source_root:
        name, separator, locator = binding.partition("=")
        if not separator or not name or not locator or name in roots or not Path(locator).is_dir():
            raise click.UsageError("--source-root needs a unique NAME and an existing directory in NAME=PATH.")
        roots[name] = Path(locator).resolve()
    try:
        import flask  # noqa: F401
    except ImportError:
        raise click.ClickException(
            'Flask is required: python -m pip install "flask>=3.1,<3.2"'
        ) from None
    from radiomicviz.viewer.catalog import CatalogError
    from radiomicviz.viewer.server import ViewerStartError, run_server

    try:
        run_server(
            manifest_path,
            image=image, masks=mask, labels=labels, maps=maps, dataset=dataset, results=results, source_roots=roots,
            host=host,
            port=port,
            open_browser=not no_browser,
            variant=variant,
            cache_mb=cache_mb,
            verify_integrity=verify_integrity,
            blind=blind,
            allow_remote=allow_remote,
            simple=simple,
        )
    except (CatalogError, ViewerStartError) as exc:
        raise click.ClickException(str(exc)) from None
