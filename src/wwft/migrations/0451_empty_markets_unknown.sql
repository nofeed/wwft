-- An empty markets list was accepted until 0.1.1; markets now needs a pack, so an empty one, in any layer,
-- reads as unknown.
DELETE FROM preferences
WHERE (field = 'markets' OR field LIKE 'profile:%/markets' OR field LIKE 'search:%/markets')
    AND json_type(value) = 'array' AND json_array_length(value) = 0;
