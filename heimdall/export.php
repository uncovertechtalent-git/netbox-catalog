// netbox-catalog: read-only export of Heimdall tiles and tag links, for `netbox_catalog.py heimdall`.
// Run: docker exec -i -u abc <heimdall container> php /app/www/artisan tinker < heimdall/export.php
echo "NBC-EXPORT:" . json_encode([
    'items' => DB::table('items')->whereNull('deleted_at')->get(['id', 'title', 'url', 'type', 'pinned', 'order']),
    'links' => DB::table('item_tag')->get(['item_id', 'tag_id']),
]) . "\n";
