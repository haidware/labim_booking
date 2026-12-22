import 'dart:convert';

import 'package:http/http.dart' as http;

const apiBaseUrl = String.fromEnvironment('API_BASE_URL', defaultValue: '');

class BookingApiException implements Exception {
  const BookingApiException(this.message, {this.statusCode});

  final String message;
  final int? statusCode;

  @override
  String toString() => message;
}

class Hotel {
  const Hotel({
    required this.id,
    required this.slug,
    required this.name,
    required this.address,
    required this.city,
    required this.state,
    required this.availableRoomCount,
    required this.lowestRate,
    required this.coverPhotoUrl,
    this.description = '',
    this.photoUrls = const [],
    this.videoUrl,
    this.upcomingEvent,
    this.managerWhatsapp = '',
    this.lowestOriginalRate,
    this.discountPercent = 0,
  });

  factory Hotel.fromJson(Map<String, dynamic> json) {
    return Hotel(
      id: json['id']?.toString() ?? '',
      slug: json['slug']?.toString() ?? '',
      name: json['name']?.toString() ?? 'Hotel',
      address: json['address']?.toString() ?? '',
      city: json['city']?.toString() ?? '',
      state: json['state']?.toString() ?? '',
      availableRoomCount: (json['available_room_count'] as num?)?.toInt() ?? 0,
      lowestRate: (json['lowest_rate'] as num?)?.toDouble(),
      coverPhotoUrl: json['cover_photo_url']?.toString(),
      description: json['description']?.toString() ?? '',
      photoUrls: (json['photo_urls'] as List<dynamic>? ?? const [])
          .map((photo) => photo.toString())
          .toList(),
      videoUrl: json['video_url']?.toString(),
      upcomingEvent: json['upcoming_event'] is Map<String, dynamic>
          ? HotelEvent.fromJson(json['upcoming_event'] as Map<String, dynamic>)
          : null,
      managerWhatsapp: json['manager_whatsapp']?.toString() ?? '',
      lowestOriginalRate: (json['lowest_original_rate'] as num?)?.toDouble(),
      discountPercent: (json['discount_percent'] as num?)?.toInt() ?? 0,
    );
  }

  final String id;
  final String slug;
  final String name;
  final String address;
  final String city;
  final String state;
  final int availableRoomCount;
  final double? lowestRate;
  final String? coverPhotoUrl;
  final String description;
  final List<String> photoUrls;
  final String? videoUrl;
  final HotelEvent? upcomingEvent;
  final String managerWhatsapp;
  final double? lowestOriginalRate;
  final int discountPercent;

  String get location =>
      [city, state].where((part) => part.isNotEmpty).join(', ');

  String get displayAddress {
    final parts = address
        .split(',')
        .map((part) => part.trim())
        .where((part) => part.isNotEmpty)
        .toList();
    final existingParts = parts.map((part) => part.toLowerCase()).toSet();
    for (final part in [city, state]) {
      final normalized = part.trim();
      if (normalized.isNotEmpty &&
          existingParts.add(normalized.toLowerCase())) {
        parts.add(normalized);
      }
    }
    return parts.join(', ');
  }
}

class HotelRoom {
  const HotelRoom({
    required this.number,
    required this.type,
    required this.beds,
    required this.rate,
    required this.description,
    required this.photoUrls,
    this.videoUrl,
    this.originalRate,
    this.discountPercent = 0,
  });

  factory HotelRoom.fromJson(Map<String, dynamic> json) {
    return HotelRoom(
      number: json['number']?.toString() ?? '',
      type: json['type']?.toString() ?? 'Room',
      beds: (json['beds'] as num?)?.toInt() ?? 1,
      rate: (json['rate'] as num?)?.toDouble() ?? 0,
      description: json['description']?.toString() ?? '',
      photoUrls: (json['photo_urls'] as List<dynamic>? ?? const [])
          .map((photo) => photo.toString())
          .toList(),
      videoUrl: json['video_url']?.toString(),
      originalRate: (json['original_rate'] as num?)?.toDouble(),
      discountPercent: (json['discount_percent'] as num?)?.toInt() ?? 0,
    );
  }

  final String number;
  final String type;
  final int beds;
  final double rate;
  final String description;
  final List<String> photoUrls;
  final String? videoUrl;
  final double? originalRate;
  final int discountPercent;
}

class HotelEvent {
  const HotelEvent({
    required this.id,
    required this.title,
    required this.description,
    required this.imageUrl,
    required this.readMoreUrl,
    required this.startDate,
    required this.endDate,
    this.premiumPackages = const [],
  });

  factory HotelEvent.fromJson(Map<String, dynamic> json) {
    return HotelEvent(
      id: json['id']?.toString() ?? '',
      title: json['title']?.toString() ?? 'Hotel event',
      description: json['description']?.toString() ?? '',
      imageUrl: json['image_url']?.toString() ?? '',
      readMoreUrl: json['read_more_url']?.toString() ?? '',
      startDate: json['start_date']?.toString() ?? '',
      endDate: json['end_date']?.toString() ?? '',
      premiumPackages: (json['premium_packages'] as List<dynamic>? ?? const [])
          .whereType<Map<String, dynamic>>()
          .map(EventPremiumPackage.fromJson)
          .toList(),
    );
  }

  final String id;
  final String title;
  final String description;
  final String imageUrl;
  final String readMoreUrl;
  final String startDate;
  final String endDate;
  final List<EventPremiumPackage> premiumPackages;
}

class EventPremiumCharge {
  const EventPremiumCharge({required this.name, required this.amount});

  factory EventPremiumCharge.fromJson(Map<String, dynamic> json) {
    return EventPremiumCharge(
      name: json['name']?.toString() ?? '',
      amount: (json['amount'] as num?)?.toInt() ?? 0,
    );
  }

  final String name;
  final int amount;
}

class EventPremiumPackage {
  const EventPremiumPackage({
    required this.id,
    required this.name,
    required this.description,
    required this.ticketFee,
    required this.partnerFee,
    required this.additionalCharges,
  });

  factory EventPremiumPackage.fromJson(Map<String, dynamic> json) {
    return EventPremiumPackage(
      id: json['id']?.toString() ?? '',
      name: json['name']?.toString() ?? '',
      description: json['description']?.toString() ?? '',
      ticketFee: (json['ticket_fee'] as num?)?.toInt() ?? 0,
      partnerFee: (json['partner_fee'] as num?)?.toInt() ?? 0,
      additionalCharges:
          (json['additional_charges'] as List<dynamic>? ?? const [])
              .whereType<Map<String, dynamic>>()
              .map(EventPremiumCharge.fromJson)
              .toList(),
    );
  }

  final String id;
  final String name;
  final String description;
  final int ticketFee;
  final int partnerFee;
  final List<EventPremiumCharge> additionalCharges;
}

class BookingConfirmation {
  const BookingConfirmation({
    required this.reference,
    required this.hotelName,
    required this.roomNumber,
    required this.roomType,
    required this.checkIn,
    required this.checkOut,
    required this.amount,
    required this.checkoutUrl,
    required this.emailNotificationSent,
    required this.pushToken,
    required this.pushPublicKey,
    this.eventTitle = '',
    this.eventDescription = '',
    this.eventStartDate = '',
    this.eventEndDate = '',
    this.packageName = '',
    this.packageDescription = '',
    this.ticketQuantity = 0,
    this.roomSubtotal = 0,
    this.ticketFee = 0,
    this.partnerFee = 0,
    this.additionalCharges = const [],
  });

  factory BookingConfirmation.fromJson(Map<String, dynamic> json) {
    return BookingConfirmation(
      reference: json['reference']?.toString() ?? '',
      hotelName: json['hotel_name']?.toString() ?? '',
      roomNumber: json['room_number']?.toString() ?? '',
      roomType: json['room_type']?.toString() ?? '',
      checkIn: json['check_in']?.toString() ?? '',
      checkOut: json['check_out']?.toString() ?? '',
      amount: (json['amount'] as num?)?.toDouble() ?? 0,
      checkoutUrl: json['checkout_url']?.toString() ?? '',
      emailNotificationSent: json['email_notification_sent'] == true,
      pushToken: json['push_token']?.toString() ?? '',
      pushPublicKey: json['push_public_key']?.toString() ?? '',
      eventTitle: json['event_title']?.toString() ?? '',
      eventDescription: json['event_description']?.toString() ?? '',
      eventStartDate: json['event_start_date']?.toString() ?? '',
      eventEndDate: json['event_end_date']?.toString() ?? '',
      packageName: json['package_name']?.toString() ?? '',
      packageDescription: json['package_description']?.toString() ?? '',
      ticketQuantity: (json['ticket_quantity'] as num?)?.toInt() ?? 0,
      roomSubtotal: (json['room_subtotal'] as num?)?.toDouble() ?? 0,
      ticketFee: (json['ticket_fee'] as num?)?.toDouble() ?? 0,
      partnerFee: (json['partner_fee'] as num?)?.toDouble() ?? 0,
      additionalCharges:
          (json['additional_charges'] as List<dynamic>? ?? const [])
              .whereType<Map<String, dynamic>>()
              .map((charge) => EventPremiumCharge.fromJson(charge))
              .toList(),
    );
  }

  final String reference;
  final String hotelName;
  final String roomNumber;
  final String roomType;
  final String checkIn;
  final String checkOut;
  final double amount;
  final String checkoutUrl;
  final bool emailNotificationSent;
  final String pushToken;
  final String pushPublicKey;
  final String eventTitle;
  final String eventDescription;
  final String eventStartDate;
  final String eventEndDate;
  final String packageName;
  final String packageDescription;
  final int ticketQuantity;
  final double roomSubtotal;
  final double ticketFee;
  final double partnerFee;
  final List<EventPremiumCharge> additionalCharges;
}

class BookingApi {
  BookingApi({http.Client? client}) : _client = client ?? http.Client();

  final http.Client _client;

  http.Client get httpClient => _client;
  final String _baseUrl =
      (apiBaseUrl.isNotEmpty
              ? apiBaseUrl
              : Uri.base.scheme == 'http' || Uri.base.scheme == 'https'
              ? Uri.base.origin
              : 'http://127.0.0.1:5000')
          .replaceFirst(RegExp(r'/$'), '');

  Uri _uri(String path, [Map<String, String>? query]) {
    return Uri.parse('$_baseUrl$path').replace(queryParameters: query);
  }

  Uri apiUri(String path, [Map<String, String>? query]) => _uri(path, query);

  Future<Map<String, dynamic>> _get(
    String path, [
    Map<String, String>? query,
  ]) async {
    final response = await _client.get(_uri(path, query));
    return _decode(response);
  }

  Map<String, dynamic> _decode(http.Response response) {
    final dynamic decoded;
    try {
      decoded = jsonDecode(response.body);
    } on FormatException {
      throw const BookingApiException(
        'The booking service returned an invalid response.',
      );
    }
    if (decoded is! Map<String, dynamic>) {
      throw const BookingApiException(
        'The booking service returned an invalid response.',
      );
    }
    if (response.statusCode < 200 || response.statusCode >= 300) {
      throw BookingApiException(
        decoded['error']?.toString() ?? 'The request could not be completed.',
        statusCode: response.statusCode,
      );
    }
    return decoded;
  }

  Future<Map<String, dynamic>> loadConfig() async {
    return _get('/api/public/config');
  }

  Future<List<Hotel>> searchHotels({
    required String checkIn,
    required String checkOut,
    String state = '',
    String city = '',
    String priceRange = '',
    String hotelSlug = '',
    String eventName = '',
  }) async {
    final result = await _get('/api/public/hotels', {
      'check_in': checkIn,
      'check_out': checkOut,
      if (state.isNotEmpty) 'state': state,
      if (city.isNotEmpty) 'city': city,
      if (priceRange.isNotEmpty) 'price_range': priceRange,
      if (hotelSlug.isNotEmpty) 'hotel': hotelSlug,
      if (eventName.isNotEmpty) 'event_name': eventName,
    });
    return (result['hotels'] as List<dynamic>? ?? const [])
        .whereType<Map<String, dynamic>>()
        .map(Hotel.fromJson)
        .toList();
  }

  Future<List<String>> loadUpcomingHotelEventNames() async {
    final result = await _get('/api/public/hotel-event-names');
    return (result['event_names'] as List<dynamic>? ?? const [])
        .map((name) => name.toString())
        .toList();
  }

  Future<void> recordListingView({
    required String listingType,
    required String slug,
  }) async {
    final response = await _client.post(
      _uri('/api/public/listing-views'),
      headers: const {'Content-Type': 'application/json'},
      body: jsonEncode({'listing_type': listingType, 'slug': slug}),
    );
    _decode(response);
  }

  Future<List<HotelRoom>> loadRooms({
    required String hotelSlug,
    required String checkIn,
    required String checkOut,
    String priceRange = '',
    String eventId = '',
  }) async {
    final result = await _get(
      '/api/public/hotels/${Uri.encodeComponent(hotelSlug)}/rooms',
      {
        'check_in': checkIn,
        'check_out': checkOut,
        if (priceRange.isNotEmpty) 'price_range': priceRange,
        if (eventId.isNotEmpty) 'event_id': eventId,
      },
    );
    return (result['rooms'] as List<dynamic>? ?? const [])
        .whereType<Map<String, dynamic>>()
        .map(HotelRoom.fromJson)
        .toList();
  }

  Future<List<HotelEvent>> loadHotelEvents({required String hotelSlug}) async {
    final result = await _get(
      '/api/public/hotels/${Uri.encodeComponent(hotelSlug)}/events',
    );
    return (result['events'] as List<dynamic>? ?? const [])
        .whereType<Map<String, dynamic>>()
        .map(HotelEvent.fromJson)
        .toList();
  }

  Future<BookingConfirmation> createBooking({
    required Hotel hotel,
    required HotelRoom room,
    required String checkIn,
    required String checkOut,
    required String guestName,
    required String email,
    required String phone,
    String eventId = '',
    String eventPackageId = '',
  }) async {
    final response = await _client.post(
      _uri('/api/public/bookings'),
      headers: const {'Content-Type': 'application/json'},
      body: jsonEncode({
        'hotel_id': hotel.id,
        'hotel_slug': hotel.slug,
        'room_number': room.number,
        'check_in': checkIn,
        'check_out': checkOut,
        'guest_name': guestName,
        'email': email,
        'phone': phone,
        'website': '',
        if (eventId.isNotEmpty) 'event_id': eventId,
        if (eventPackageId.isNotEmpty) 'event_package_id': eventPackageId,
      }),
    );
    final result = _decode(response);
    return BookingConfirmation.fromJson(
      result['booking'] as Map<String, dynamic>? ?? const {},
    );
  }

  Future<Map<String, dynamic>> savePushSubscription({
    required String token,
    required String subscriptionJson,
  }) async {
    final response = await _client.post(
      _uri('/api/public/push-subscriptions'),
      headers: const {'Content-Type': 'application/json'},
      body: jsonEncode({
        'token': token,
        'subscription': jsonDecode(subscriptionJson),
      }),
    );
    return _decode(response);
  }

  Future<Map<String, dynamic>> getBookingStatus({required String token}) async {
    return _get('/api/public/booking-status', {'token': token});
  }

  void dispose() => _client.close();
}
