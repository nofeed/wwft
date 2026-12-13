-- Lane C's, numbered after lane D's 0250 so saved_searches exists: deleting a search drops its list entries.
CREATE TRIGGER saved_search_list_entries AFTER DELETE ON saved_searches
BEGIN
    DELETE FROM list_entries WHERE layer = 'search:' || old.name;
END;
