# Ws-Web-relic-data

**Warframe Void Relic reward distributions, acquisition history, and reward-item market quotes.**

Ws-Web-relic-data is maintained by Warframe Speed as a public reference for players, guide authors, and community tool developers. It preserves a record of what each relic contains, how refinement affects its reward distribution, and how acquisition availability changes over time. A player can look up an older relic already in their inventory, a guide author can cite a reward table at a specific revision, and a downstream tool can distinguish an acquisition rotation from a change to the relic itself.

Publishing the underlying records makes that work independently verifiable. It also gives community maintainers a historical reference when a game update replaces a relic in active acquisition and the current drop table no longer provides the same context.

## Published datasets

| Artifact | Function |
| --- | --- |
| [Release manifest](data/release-manifest.json) | Records the release identifier, byte lengths, and SHA-256 digests for the published JSON files. |
| [Relic definitions](data/relics.json) | Identifies relics and describes reward slots and opening probabilities by refinement where supported by the source. |
| [Reward item index](data/reward-items.json) | Supplies the item identities used to resolve reward metadata. |
| [Reward categories](data/item-categories.json) and [localized names](data/item-names-zh.json) | Supply classification and localization for reward items. |
| [Market quotes](data/prices.json) and [quote summary](data/prices-summary.json) | Provide listing-derived platinum estimates for reward items. |
| [Lifecycle history](data/relic-deep-date.json) and [lifecycle summary](data/relic-deep-date-summary.json) | Record relic availability events and a compact representation of that history. |
| [Varzia availability](data/varzia-pin.json) | Records availability through Varzia. |

## Provenance and interpretation

Reward quantities and opening probabilities are grounded in [Digital Extremes' published drop tables](https://www.warframe.com/droptables). Game exports and [Warframe Community Developers data](https://github.com/WFCD/warframe-items) provide supplementary evidence. The build resolves the market catalogue and acquisition index from [Ws-Web-assets](https://github.com/AdminRoc/Ws-Web-assets) at one verified commit.

### Reading reward and availability records

An opening probability describes a particular reward slot for the stated relic and refinement. The keys in a reward's `chances` object name the refinement levels for which the record supplies values. For example, the `axi_a1_relic` record identifies the Nikana Prime Blueprint as a rare reward and lists a `Radiant` value of `10.0`, meaning a 10 percent chance for that slot on a Radiant opening. Treat any unreported refinement value as unavailable and preserve explicit zeroes where present.

Mission acquisition probability answers a separate question. It describes the chance of receiving a relic from an acquisition source. The lifecycle history records changes in availability, and the Varzia file records a specific acquisition channel. Previously acquired copies can remain openable after the relic leaves the active pool. Consumers should therefore keep acquisition state separate from reward probabilities and preserve distinct relic identities when a later relic takes an earlier one's place.

### Reading reward-item quotes

The market estimate is the arithmetic mean of the second- and third-lowest sell listings returned by the quote source and requires at least three listings for a fresh estimate. A failed refresh can retain the preceding verified quote set. Display the quote timestamps with platinum values when freshness matters. A reward record without a corresponding quote still carries its reward identity and opening probability.

## Release verification and stewardship

Fetch the release manifest at a full Git commit SHA. Resolve its member paths relative to `data/` at that same revision and verify each byte count and SHA-256 digest before joining relic, reward, quote, and lifecycle records. Record both the Git SHA and the manifest's `release_id` when exporting or citing a combined dataset. The commit pins the source tree, while the release identifier fingerprints the manifested data files.

```text
https://raw.githubusercontent.com/AdminRoc/Ws-Web-relic-data/<commit-sha>/data/release-manifest.json
```

Verify a checkout from the repository root with Python 3.12.

```sh
python scripts/build_release_manifest.py --verify
```

The [data update workflow](.github/workflows/update-data.yml) builds and validates the release. The [lifecycle monitor](.github/workflows/monitor-relic-dates.yml) maintains availability records through the same publication pipeline.

## Long-term stewardship

Availability changes are recorded alongside prior lifecycle events, so a change in current status retains the chronology that preceded it. The producer resolves its shared reference inputs at a single revision, and the release manifest keeps reward, quote, and lifecycle artifacts coherent for readers. The published summary files give interfaces a smaller entry point while the detailed files remain available for inspection.

When reporting a correction, identify the relic key, release SHA, affected reward slot or event, and the source that supports the change. For a reward discrepancy, include the refinement and the exact reward name or identifier. For an availability discrepancy, include the acquisition channel and the effective date or game update. This makes corrections auditable and protects unrelated reward tables and historical records.
