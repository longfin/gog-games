"""List owned game IDs or inspect the files of one exact edition."""
from gog import Parser, PLATFORMS, catalog, run_cli, shelf


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--query", help="Literal substring of a game ID")
    mode.add_argument("--game-id", help="Exact catalog ID for file details")
    parser.add_argument("--platform", choices=(*PLATFORMS, "all"), default="all",
                        help="Filter the game shelf by advertised platform")
    args = parser.parse_args()
    if args.game_id is not None:
        if args.platform != "all":
            parser.error("File details cover all platforms.")
        return catalog(args.game_id)
    return shelf(args.query or "", args.platform)


if __name__ == "__main__":
    run_cli(main)

