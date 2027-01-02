//! Regression test for the event stream parser used by Rig.

use eventsource_stream::Eventsource;
use futures::{stream, TryStreamExt};

#[tokio::test]
async fn streamed_events_accept_optional_utf8_bom_at_any_chunk_boundary() {
    for prefix in ["", "\u{feff}"] {
        let wire = format!("{prefix}data: café\n\ndata: second\n\n");
        let bytes = wire.as_bytes();
        for split in 0..=bytes.len() {
            let (left, right) = bytes.split_at(split);
            let events = stream::iter([Ok::<_, ()>(left), Ok(right)])
                .eventsource()
                .try_collect::<Vec<_>>()
                .await
                .unwrap();
            assert_eq!(events.len(), 2, "split at byte {split}");
            assert_eq!(events[0].data, "café");
            assert_eq!(events[1].data, "second");
        }
    }
}
