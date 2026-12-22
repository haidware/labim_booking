import 'dart:async';
import 'dart:convert';
import 'dart:ui' show Size;

import 'package:flutter/material.dart'
    show
        Dialog,
        GlobalKey,
        Icons,
        Material,
        MaterialApp,
        MaterialPageRoute,
        NavigatorState,
        PageView,
        Scrollable,
        SizedBox,
        Text,
        TextFormField,
        ValueKey,
        Widget;
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:hotel_booking_web_app/main.dart';
import 'package:hotel_booking_web_app/property_category_preview_page.dart';
import 'package:hotel_booking_web_app/rental_preview_page.dart';
import 'package:hotel_booking_web_app/services/apartment_preview_api.dart';
import 'package:hotel_booking_web_app/services/booking_api.dart';
import 'package:video_player/video_player.dart' show VideoPlayer;
import 'package:video_player_platform_interface/video_player_platform_interface.dart';

class _TestVideoPlayerPlatform extends VideoPlayerPlatform {
  final Map<int, StreamController<VideoEvent>> _streams = {};
  final seekPositions = <Duration>[];
  int _nextPlayerId = 0;
  int playCount = 0;
  int playerCount = 0;

  @override
  Future<void> init() async {}

  @override
  Future<int?> createWithOptions(VideoCreationOptions options) async {
    playerCount++;
    final playerId = _nextPlayerId++;
    final events = StreamController<VideoEvent>();
    _streams[playerId] = events;
    events.add(
      VideoEvent(
        eventType: VideoEventType.initialized,
        duration: const Duration(seconds: 30),
        size: const Size(1920, 1080),
      ),
    );
    return playerId;
  }

  @override
  Stream<VideoEvent> videoEventsFor(int playerId) => _streams[playerId]!.stream;

  @override
  Future<void> setLooping(int playerId, bool looping) async {}

  @override
  Future<void> setVolume(int playerId, double volume) async {}

  @override
  Future<void> setPlaybackSpeed(int playerId, double speed) async {}

  @override
  Future<void> play(int playerId) async {
    playCount++;
  }

  @override
  Future<void> pause(int playerId) async {}

  @override
  Future<Duration> getPosition(int playerId) async => Duration.zero;

  @override
  Future<void> seekTo(int playerId, Duration position) async {
    seekPositions.add(position);
  }

  @override
  Widget buildView(int playerId) => const SizedBox.shrink();

  @override
  Future<void> dispose(int playerId) async {
    final events = _streams.remove(playerId);
    if (events != null) await events.close();
  }

  Future<void> disposeStreams() async {
    for (final stream in _streams.values) {
      await stream.close();
    }
    _streams.clear();
  }
}

class _EmptyBookingApi extends BookingApi {
  final recordedListingViews = <Map<String, String>>[];

  @override
  Future<Map<String, dynamic>> loadConfig() async => {
    'states': ['Lagos'],
    'price_ranges': [
      {'key': '10000-50000', 'label': '₦10,000–₦50,000'},
    ],
  };

  @override
  Future<List<Hotel>> searchHotels({
    required String checkIn,
    required String checkOut,
    String state = '',
    String city = '',
    String priceRange = '',
    String hotelSlug = '',
    String eventName = '',
  }) async => const [];

  @override
  Future<List<String>> loadUpcomingHotelEventNames() async => ['Test Festival'];

  @override
  Future<void> recordListingView({
    required String listingType,
    required String slug,
  }) async {
    recordedListingViews.add({'listing_type': listingType, 'slug': slug});
  }
}

class _TenHotelsApi extends _EmptyBookingApi {
  _TenHotelsApi({required this.apartment, this.count = 10});

  final bool apartment;
  final int count;

  @override
  Future<List<Hotel>> searchHotels({
    required String checkIn,
    required String checkOut,
    String state = '',
    String city = '',
    String priceRange = '',
    String hotelSlug = '',
    String eventName = '',
  }) async => List.generate(
    count,
    (index) => Hotel(
      id: '${apartment ? 'apartment' : 'hotel'}-${index + 1}',
      slug: '${apartment ? 'apartment' : 'hotel'}-${index + 1}',
      name: '${apartment ? 'Apartment' : 'Hotel'} listing ${index + 1}',
      address: 'Test Street ${index + 1}',
      city: 'Lagos',
      state: 'Lagos',
      availableRoomCount: 1,
      lowestRate: 25000,
      coverPhotoUrl: null,
    ),
  );
}

class _BookingFlowApi extends _EmptyBookingApi {
  String? savedPushToken;
  String? savedPushSubscription;
  String? lastLoadedEventId;
  String? lastEventNameFilter;
  String? lastLoadedCheckIn;
  String? lastLoadedCheckOut;
  bool bookingApproved = false;
  bool paymentReceived = false;
  Completer<BookingConfirmation>? bookingCompleter;

  @override
  Future<Map<String, dynamic>> loadConfig() async => {
    'states': ['Lagos'],
    'price_ranges': [
      {'key': '10000-50000', 'label': '₦10,000–₦50,000'},
    ],
    'push_public_key': 'test-vapid-public-key',
  };

  static const hotel = Hotel(
    id: '1',
    slug: 'labim-hotel',
    name: 'Labim Hotel and Suite',
    address: '12 Palm Avenue',
    city: 'Abuja',
    state: 'FCT',
    availableRoomCount: 1,
    lowestRate: 30000,
    coverPhotoUrl: null,
    description: 'A quiet city hotel with breakfast.',
    photoUrls: [
      'https://example.com/hotel-front.jpg',
      'https://example.com/hotel-lobby.jpg',
    ],
    videoUrl: 'https://example.com/hotel-advert.mp4',
    upcomingEvent: HotelEvent(
      id: 'event-1',
      title: 'Test Festival',
      description: 'Live music and local food.',
      imageUrl: 'https://example.com/festival.jpg',
      readMoreUrl: 'https://example.com/festival',
      startDate: '2099-06-10',
      endDate: '2099-06-12',
    ),
  );

  static const room = HotelRoom(
    number: '101',
    type: 'Standard',
    beds: 1,
    rate: 30000,
    description: '',
    photoUrls: [],
  );

  static const event = HotelEvent(
    id: 'event-1',
    title: 'Test Festival',
    description: 'Live music and local food.',
    imageUrl: 'https://example.com/festival.jpg',
    readMoreUrl: 'https://example.com/festival',
    startDate: '2099-06-10',
    endDate: '2099-06-12',
  );

  static const premiumPackage = EventPremiumPackage(
    id: 'package-1',
    name: 'Festival Premium',
    description: 'Includes festival entry.',
    ticketFee: 7000,
    partnerFee: 12000,
    additionalCharges: [
      EventPremiumCharge(name: 'Festival shuttle', amount: 3000),
    ],
  );

  static const premiumEvent = HotelEvent(
    id: 'event-1',
    title: 'Test Festival',
    description: 'Live music and local food.',
    imageUrl: 'https://example.com/festival.jpg',
    readMoreUrl: 'https://example.com/festival',
    startDate: '2099-06-10',
    endDate: '2099-06-10',
    premiumPackages: [premiumPackage],
  );

  @override
  Future<List<Hotel>> searchHotels({
    required String checkIn,
    required String checkOut,
    String state = '',
    String city = '',
    String priceRange = '',
    String hotelSlug = '',
    String eventName = '',
  }) async {
    lastEventNameFilter = eventName;
    return [hotel];
  }

  @override
  Future<List<HotelRoom>> loadRooms({
    required String hotelSlug,
    required String checkIn,
    required String checkOut,
    String priceRange = '',
    String eventId = '',
  }) async {
    lastLoadedEventId = eventId.isEmpty ? null : eventId;
    lastLoadedCheckIn = checkIn;
    lastLoadedCheckOut = checkOut;
    return [room];
  }

  @override
  Future<List<HotelEvent>> loadHotelEvents({required String hotelSlug}) async =>
      [event];

  @override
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
    final pendingBooking = bookingCompleter;
    if (pendingBooking != null) return pendingBooking.future;
    return BookingConfirmation(
      reference: '42',
      hotelName: hotel.name,
      roomNumber: room.number,
      roomType: room.type,
      checkIn: checkIn,
      checkOut: checkOut,
      amount: room.rate,
      checkoutUrl: 'https://checkout.paystack.com/test-payment',
      emailNotificationSent: true,
      pushToken: 'signed-push-token',
      pushPublicKey: 'test-vapid-public-key',
    );
  }

  @override
  Future<Map<String, dynamic>> savePushSubscription({
    required String token,
    required String subscriptionJson,
  }) async {
    savedPushToken = token;
    savedPushSubscription = subscriptionJson;
    return {
      'enabled': true,
      'booking_approved': false,
      'notification_sent': false,
    };
  }

  @override
  Future<Map<String, dynamic>> getBookingStatus({required String token}) async {
    expect(token, 'signed-push-token');
    return {
      'status': bookingApproved ? 'approved' : 'pending',
      'booking_approved': bookingApproved,
      'payment_received': paymentReceived,
      'controller_whatsapp_url': paymentReceived
          ? 'https://wa.me/2348000000000?text=payment'
          : '',
      'notification_sent': bookingApproved,
      'receipt_url': bookingApproved
          ? 'https://example.com/booking/receipt?token=approved'
          : '',
    };
  }
}

class _NoHotelEventsApi extends _BookingFlowApi {
  @override
  Future<List<HotelEvent>> loadHotelEvents({required String hotelSlug}) async =>
      [];
}

class _PremiumBookingFlowApi extends _BookingFlowApi {
  @override
  Future<List<HotelEvent>> loadHotelEvents({required String hotelSlug}) async =>
      [_BookingFlowApi.premiumEvent];
}

class _NoPartnerFeeBookingFlowApi extends _BookingFlowApi {
  @override
  Future<List<HotelEvent>> loadHotelEvents({required String hotelSlug}) async =>
      [
        const HotelEvent(
          id: 'event-1',
          title: 'Test Festival',
          description: 'Live music and local food.',
          imageUrl: 'https://example.com/festival.jpg',
          readMoreUrl: 'https://example.com/festival',
          startDate: '2099-06-10',
          endDate: '2099-06-10',
          premiumPackages: [
            EventPremiumPackage(
              id: 'package-1',
              name: 'Festival Premium',
              description: 'Includes festival entry.',
              ticketFee: 7000,
              partnerFee: 0,
              additionalCharges: [],
            ),
          ],
        ),
      ];
}

class _AvailabilityConflictBookingApi extends _BookingFlowApi {
  int roomLoads = 0;

  @override
  Future<List<HotelRoom>> loadRooms({
    required String hotelSlug,
    required String checkIn,
    required String checkOut,
    String priceRange = '',
    String eventId = '',
  }) async {
    roomLoads++;
    return roomLoads == 1 ? [_BookingFlowApi.room] : const [];
  }

  @override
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
    throw const BookingApiException(
      'This room is no longer available for online booking.',
      statusCode: 409,
    );
  }
}

class _RoomCategoriesBookingApi extends _ManyRoomsBookingApi {
  @override
  Future<List<HotelRoom>> loadRooms({
    required String hotelSlug,
    required String checkIn,
    required String checkOut,
    String priceRange = '',
    String eventId = '',
  }) async => [
    for (var index = 0; index < 7; index++)
      HotelRoom(
        number: '${101 + index}',
        type: 'Standard',
        beds: 1,
        rate: 30000,
        description: '',
        photoUrls: const [],
      ),
    for (var index = 0; index < 2; index++)
      HotelRoom(
        number: '${201 + index}',
        type: 'Executive',
        beds: 1,
        rate: 50000,
        description: '',
        photoUrls: const [],
      ),
  ];
}

class _ApartmentFlowApi extends _EmptyBookingApi {
  static const apartment = Hotel(
    id: 'shortlet-1',
    slug: 'serviced-city-apartment',
    name: 'Serviced city apartment',
    address: '12 Palm Avenue',
    city: 'Lagos',
    state: 'Lagos',
    availableRoomCount: 1,
    lowestRate: 75000,
    coverPhotoUrl: null,
    managerWhatsapp: '+2348012345678',
  );

  static const unit = HotelRoom(
    number: 'serviced-city-apartment',
    type: '2 bedroom shortlet',
    beds: 2,
    rate: 75000,
    description: 'Furnished shortlet apartment.',
    photoUrls: [],
    videoUrl: 'https://example.com/serviced-apartment.mp4',
  );

  @override
  Future<List<Hotel>> searchHotels({
    required String checkIn,
    required String checkOut,
    String state = '',
    String city = '',
    String priceRange = '',
    String hotelSlug = '',
    String eventName = '',
  }) async => [apartment];

  @override
  Future<List<HotelRoom>> loadRooms({
    required String hotelSlug,
    required String checkIn,
    required String checkOut,
    String priceRange = '',
    String eventId = '',
  }) async => [unit];
}

class _ManyRoomsBookingApi extends _EmptyBookingApi {
  static const hotel = Hotel(
    id: 'hotel-many-rooms',
    slug: 'hotel-many-rooms',
    name: 'Hotel with Many Rooms',
    address: '12 Palm Avenue',
    city: 'Abuja',
    state: 'FCT',
    availableRoomCount: 12,
    lowestRate: 30000,
    coverPhotoUrl: null,
  );

  @override
  Future<List<Hotel>> searchHotels({
    required String checkIn,
    required String checkOut,
    String state = '',
    String city = '',
    String priceRange = '',
    String hotelSlug = '',
    String eventName = '',
  }) async => [hotel];

  @override
  Future<List<HotelRoom>> loadRooms({
    required String hotelSlug,
    required String checkIn,
    required String checkOut,
    String priceRange = '',
    String eventId = '',
  }) async => List.generate(
    12,
    (index) => HotelRoom(
      number: '${101 + index}',
      type: 'Standard',
      beds: 1,
      rate: 30000,
      description: '',
      photoUrls: index == 0
          ? const [
              'https://example.com/room-101.jpg',
              'https://example.com/room-101-window.jpg',
            ]
          : const [],
      videoUrl: index == 0 ? 'https://example.com/room-101.mp4' : null,
    ),
  );
}

class _DiscountBookingApi extends _BookingFlowApi {
  @override
  Future<List<HotelRoom>> loadRooms({
    required String hotelSlug,
    required String checkIn,
    required String checkOut,
    String priceRange = '',
    String eventId = '',
  }) async => [
    const HotelRoom(
      number: '101',
      type: 'Standard',
      beds: 1,
      rate: 47500,
      originalRate: 50000,
      discountPercent: 5,
      description: '',
      photoUrls: [],
    ),
  ];
}

void main() {
  test('hotel parses its homepage upcoming event preview', () {
    final hotel = Hotel.fromJson({
      'id': '1',
      'slug': 'labim-hotel',
      'upcoming_event': {
        'id': 'event-1',
        'title': 'Test Festival',
        'description': 'Live music and local food.',
        'image_url': 'https://example.com/festival.jpg',
        'read_more_url': 'https://example.com/festival',
        'start_date': '2099-06-10',
        'end_date': '2099-06-12',
      },
    });

    expect(hotel.upcomingEvent?.id, 'event-1');
    expect(hotel.upcomingEvent?.title, 'Test Festival');
  });

  testWidgets('hotel room selection stays standard without an event link', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final api = _BookingFlowApi();
    final eventPageUris = <Uri>[];
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: api,
          eventPageLauncher: (uri) async {
            eventPageUris.add(uri);
            return true;
          },
          installPromptDismissed: () => true,
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
          notificationPermissionState: () => 'unsupported',
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('View Events'), findsOneWidget);
    await tester.ensureVisible(find.text('View Events'));
    await tester.tap(find.text('View Events'));
    await tester.pumpAndSettle();
    expect(find.text('Test Festival'), findsNWidgets(2));
    expect(find.byKey(const ValueKey('event-image-event-1')), findsOneWidget);
    expect(find.text('Read more about this event'), findsOneWidget);
    expect(find.text('Choose package'), findsNothing);
    await tester.tap(find.byKey(const ValueKey('event-image-event-1')));
    await tester.pumpAndSettle();
    expect(
      find.byKey(const ValueKey('expanded-event-dialog-event-1')),
      findsOneWidget,
    );
    await tester.tap(find.byTooltip('Close expanded event image'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Read more about this event'));
    await tester.pumpAndSettle();
    expect(eventPageUris, [Uri.parse('https://example.com/festival')]);

    await tester.ensureVisible(find.text('Labim Hotel and Suite'));
    await tester.tap(find.text('Labim Hotel and Suite'));
    await tester.pumpAndSettle();

    expect(find.text('Event booking'), findsNothing);
    await tester.ensureVisible(find.text('Select this room'));
    await tester.tap(find.text('Select this room'));
    await tester.pumpAndSettle();
    expect(find.text('Guest details'), findsOneWidget);
    expect(find.textContaining('Event selected:'), findsNothing);
  });

  testWidgets('event package action opens its configured read-more page', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final api = _PremiumBookingFlowApi();
    final eventPageUris = <Uri>[];
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: api,
          eventPageLauncher: (uri) async {
            eventPageUris.add(uri);
            return true;
          },
          installPromptDismissed: () => true,
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
          notificationPermissionState: () => 'unsupported',
        ),
      ),
    );
    await tester.pumpAndSettle();

    await tester.ensureVisible(find.text('View Events'));
    await tester.tap(find.text('View Events'));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('event-image-event-1')), findsOneWidget);
    expect(find.text('Open event page to book this package'), findsOneWidget);

    await tester.ensureVisible(
      find.text('Open event page to book this package'),
    );
    await tester.tap(find.text('Open event page to book this package'));
    await tester.pumpAndSettle();

    expect(eventPageUris, [Uri.parse('https://example.com/festival')]);
    expect(api.lastLoadedEventId, isNull);
    expect(find.text('View Events'), findsOneWidget);
  });

  testWidgets('Controller package link carries the package into room selection', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final api = _PremiumBookingFlowApi();
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: api,
          initialUri: Uri.parse(
            'https://naijarooms.com/?hotel=labim-hotel&event=event-1&package=package-1',
          ),
          installPromptDismissed: () => true,
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
          notificationPermissionState: () => 'unsupported',
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('View Events'), findsNothing);
    expect(find.text('Event booking'), findsNothing);
    expect(api.lastLoadedEventId, 'event-1');
    expect(api.lastLoadedCheckIn, '2099-06-10');
    expect(api.lastLoadedCheckOut, '2099-06-11');
    expect(find.text('Premium package: Festival Premium'), findsOneWidget);
    expect(find.textContaining('One event ticket: ₦7,000'), findsOneWidget);
    expect(find.textContaining('Partner fee: ₦12,000'), findsOneWidget);
    await tester.ensureVisible(find.text('Select this room'));
    await tester.tap(find.text('Select this room'));
    await tester.pumpAndSettle();

    expect(find.text('Guest details'), findsOneWidget);
    expect(find.text('Premium package: Festival Premium'), findsNWidgets(2));
    expect(find.textContaining('Guaranteed partner fee'), findsOneWidget);
    expect(find.textContaining('Festival shuttle'), findsNWidgets(2));
    expect(find.textContaining('Estimated Paystack total'), findsOneWidget);
  });

  testWidgets('public event permalink opens the hotel profile on its slide', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final api = _BookingFlowApi();
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: api,
          initialUri: Uri.parse(
            'https://naijarooms.com/events/labim-hotel/event-1',
          ),
          installPromptDismissed: () => true,
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
          notificationPermissionState: () => 'unsupported',
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(
      find.text('Find your room at Labim Hotel and Suite'),
      findsOneWidget,
    );
    expect(
      find.byKey(const ValueKey('hotel-promo-event-event-1')),
      findsOneWidget,
    );
    expect(find.text('Read more about this event'), findsOneWidget);
    expect(api.lastLoadedEventId, 'event-1');
    expect(find.text('Guest details'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('public hotel permalink opens the hotel profile', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final api = _BookingFlowApi();
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: api,
          initialUri: Uri.parse('https://naijarooms.com/hotels/labim-hotel'),
          installPromptDismissed: () => true,
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
          notificationPermissionState: () => 'unsupported',
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(
      find.text('Find your room at Labim Hotel and Suite'),
      findsOneWidget,
    );
    expect(find.text('Guest details'), findsNothing);
    expect(api.lastLoadedEventId, isNull);
    expect(tester.takeException(), isNull);
  });

  testWidgets('hides partner fee when package has no selected partner', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final api = _NoPartnerFeeBookingFlowApi();
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: api,
          initialUri: Uri.parse(
            'https://naijarooms.com/?hotel=labim-hotel&event=event-1&package=package-1',
          ),
          installPromptDismissed: () => true,
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
          notificationPermissionState: () => 'unsupported',
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.textContaining('Partner fee:'), findsNothing);
    await tester.ensureVisible(find.text('Select this room'));
    await tester.tap(find.text('Select this room'));
    await tester.pumpAndSettle();

    expect(find.text('Guest details'), findsOneWidget);
    expect(find.textContaining('Guaranteed partner fee'), findsNothing);
  });

  test('hotel JSON includes its description and advert video', () {
    final hotel = Hotel.fromJson({
      'id': '1',
      'slug': 'test-hotel',
      'name': 'Test Hotel',
      'address': '12 Palm Avenue',
      'city': 'Abuja',
      'state': 'FCT',
      'available_room_count': 20,
      'lowest_rate': 30000,
      'lowest_original_rate': 50000,
      'discount_percent': 5,
      'cover_photo_url': null,
      'description': 'A quiet city hotel.',
      'photo_urls': [],
      'video_url': 'https://example.com/hotel-advert.mp4',
    });

    expect(hotel.availableRoomCount, 20);
    expect(hotel.description, 'A quiet city hotel.');
    expect(hotel.lowestOriginalRate, 50000);
    expect(hotel.discountPercent, 5);
    expect(hotel.photoUrls, isEmpty);
    expect(hotel.videoUrl, 'https://example.com/hotel-advert.mp4');
  });

  test('room JSON includes the optional video in its media gallery', () {
    final room = HotelRoom.fromJson({
      'number': '101',
      'type': 'Standard',
      'beds': 1,
      'rate': 30000,
      'original_rate': 50000,
      'discount_percent': 5,
      'photo_urls': ['https://example.com/room-1.jpg'],
      'video_url': 'https://example.com/room-tour.mp4',
    });

    expect(room.photoUrls, ['https://example.com/room-1.jpg']);
    expect(room.videoUrl, 'https://example.com/room-tour.mp4');
    expect(room.rate, 30000);
    expect(room.originalRate, 50000);
    expect(room.discountPercent, 5);
  });

  test(
    'booking API preserves availability conflict status for room refresh',
    () async {
      final api = BookingApi(
        client: MockClient(
          (_) async => http.Response(
            jsonEncode({
              'error': 'This room is no longer available for online booking.',
            }),
            409,
          ),
        ),
      );
      addTearDown(api.dispose);

      await expectLater(
        api.createBooking(
          hotel: _BookingFlowApi.hotel,
          room: _BookingFlowApi.room,
          checkIn: '2026-11-16',
          checkOut: '2026-11-17',
          guestName: 'Guest Name',
          email: 'guest@example.com',
          phone: '08000000000',
        ),
        throwsA(
          isA<BookingApiException>().having(
            (error) => error.statusCode,
            'statusCode',
            409,
          ),
        ),
      );
    },
  );

  testWidgets('booking conflict refreshes and removes the unavailable room', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: _AvailabilityConflictBookingApi(),
          installPromptDismissed: () => true,
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
          notificationPermissionState: () => 'unsupported',
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('View rooms'));
    await tester.tap(find.text('View rooms'));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('Select this room'));
    await tester.tap(find.text('Select this room'));
    await tester.pumpAndSettle();

    await tester.enterText(find.byType(TextFormField).at(0), 'Guest Name');
    await tester.enterText(
      find.byType(TextFormField).at(1),
      'guest@example.com',
    );
    await tester.enterText(find.byType(TextFormField).at(2), '08000000000');
    await tester.ensureVisible(
      find.text('Request booking and pay with Paystack'),
    );
    await tester.tap(find.text('Request booking and pay with Paystack'));
    await tester.pumpAndSettle();

    expect(find.byType(Dialog), findsNothing);
    expect(find.text('No listed rooms available'), findsOneWidget);
    expect(
      find.textContaining('The available room list has been refreshed.'),
      findsOneWidget,
    );
    expect(tester.takeException(), isNull);
  });

  test('hotel display address includes address, city, and state once', () {
    const hotel = Hotel(
      id: '1',
      slug: 'test-hotel',
      name: 'Test Hotel',
      address: '12 Palm Avenue, Abuja',
      city: 'Abuja',
      state: 'FCT',
      availableRoomCount: 0,
      lowestRate: null,
      coverPhotoUrl: null,
    );

    expect(hotel.displayAddress, '12 Palm Avenue, Abuja, FCT');
  });

  test('hotel API includes the requested shared hotel in its search', () async {
    final api = BookingApi(
      client: MockClient((request) async {
        expect(request.url.path, '/api/public/hotels');
        expect(request.url.queryParameters['hotel'], 'test-hotel');
        expect(request.url.queryParameters['event_name'], 'Test Festival');
        return http.Response(
          jsonEncode({
            'hotels': [
              {
                'id': 'hotel-1',
                'slug': 'test-hotel',
                'name': 'Test Hotel',
                'address': '1 Main Road',
                'city': 'Lagos',
                'state': 'Lagos',
                'available_room_count': 0,
                'lowest_rate': null,
              },
            ],
          }),
          200,
        );
      }),
    );
    addTearDown(api.dispose);

    final hotels = await api.searchHotels(
      checkIn: '2026-10-22',
      checkOut: '2026-10-23',
      hotelSlug: 'test-hotel',
      eventName: 'Test Festival',
    );

    expect(hotels.single.slug, 'test-hotel');
    expect(hotels.single.availableRoomCount, 0);
  });

  test('hotel API loads saved upcoming event names', () async {
    final api = BookingApi(
      client: MockClient((request) async {
        expect(request.url.path, '/api/public/hotel-event-names');
        return http.Response(
          jsonEncode({
            'event_names': ['Test Festival'],
          }),
          200,
        );
      }),
    );
    addTearDown(api.dispose);

    expect(await api.loadUpcomingHotelEventNames(), ['Test Festival']);
  });

  test(
    'apartment API sends search filters to the live listings endpoint',
    () async {
      final api = ApartmentPreviewApi(
        client: MockClient((request) async {
          expect(request.url.path, '/api/public/apartments');
          expect(request.url.queryParameters['city'], 'lagos');
          expect(request.url.queryParameters['state'], 'Lagos');
          expect(request.url.queryParameters['price_range'], '50000-100000');
          expect(
            request.url.queryParameters['hotel'],
            'serviced-city-apartment',
          );
          return http.Response(
            jsonEncode({
              'apartments': [
                {
                  'id': 'shortlet-1',
                  'slug': 'serviced-city-apartment',
                  'name': 'Serviced city apartment',
                  'address': '12 Palm Avenue',
                  'city': 'Lagos',
                  'state': 'Lagos',
                  'available_room_count': 1,
                  'lowest_rate': 75000,
                  'manager_whatsapp': '+2348012345678',
                },
              ],
            }),
            200,
          );
        }),
      );
      addTearDown(api.dispose);

      final apartments = await api.searchHotels(
        checkIn: '2026-10-22',
        checkOut: '2026-10-23',
        city: 'lagos',
        state: 'Lagos',
        priceRange: '50000-100000',
        hotelSlug: 'serviced-city-apartment',
      );

      expect(apartments.single.name, 'Serviced city apartment');
      expect(apartments.single.managerWhatsapp, '+2348012345678');
    },
  );

  testWidgets('hotel booking homepage offers hotel and homes tabs', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(
      HotelBookingApp(bookingPage: HotelBookingPage(api: _EmptyBookingApi())),
    );
    await tester.pumpAndSettle();

    expect(
      find.text('Your stay. Your choice. All in one place.'),
      findsOneWidget,
    );
    expect(find.text('Find. Compare. Book.'), findsOneWidget);
    expect(find.text('Your next stay starts here.'), findsOneWidget);
    expect(
      find.textContaining('Discover live available hotel rooms'),
      findsOneWidget,
    );
    expect(find.text('How NaijaRooms works'), findsOneWidget);
    expect(
      find.text('Only onboarded hotels with active staff are listed.'),
      findsOneWidget,
    );
    expect(
      find.text(
        'Explore live available rooms and submit your booking request.',
      ),
      findsOneWidget,
    );
    expect(find.text('Pay securely through Paystack.'), findsOneWidget);
    expect(
      find.textContaining(
        'Reception approves your booking after Paystack verifies payment.',
      ),
      findsOneWidget,
    );
    expect(
      find.textContaining('manage online and physical bookings'),
      findsOneWidget,
    );
    expect(find.text('Hotels'), findsOneWidget);
    expect(find.text('Apartment'), findsOneWidget);
    expect(find.text('Apartment Admin'), findsNothing);
    expect(find.text('Homes'), findsOneWidget);
    expect(find.text('Land/Properties'), findsOneWidget);
    expect(find.text('Live hotels'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('hotel listings paginate five at a time', (tester) async {
    await _verifyCatalogPagination(tester, apartment: false);
  });

  testWidgets('apartment listings paginate five at a time', (tester) async {
    await _verifyCatalogPagination(tester, apartment: true);
  });

  testWidgets('single-page hotel and apartment results show pagination', (
    tester,
  ) async {
    await _verifySinglePageCatalog(tester, apartment: false);
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pumpAndSettle();
    await _verifySinglePageCatalog(tester, apartment: true);
  });

  testWidgets('rental preview provides tabs back to hotels', (tester) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(const MaterialApp(home: RentalPreviewPage()));
    await tester.pumpAndSettle();

    expect(find.text('Hotels'), findsOneWidget);
    expect(find.text('Apartment'), findsOneWidget);
    expect(find.text('Homes'), findsOneWidget);
    expect(find.text('Land/Properties'), findsOneWidget);
    expect(find.text('Preview inspection'), findsNWidgets(5));
    expect(find.textContaining('Showing 1–5 of 6 listings'), findsOneWidget);
    await tester.scrollUntilVisible(
      find.byTooltip('Next page'),
      500,
      scrollable: find.byType(Scrollable).first,
    );
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Next page'));
    await tester.pumpAndSettle();
    expect(find.text('Newly built 3-bedroom bungalow'), findsOneWidget);
    expect(find.text('Bright 2-bedroom terrace'), findsNothing);
    expect(find.textContaining('Showing 6–6 of 6 listings'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('apartment page shows live shortlet search and admin access', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: _ApartmentFlowApi(),
          apartmentPreview: true,
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(
      find.text('Find your apartment. Make your stay your own.'),
      findsOneWidget,
    );
    expect(find.byTooltip('Apartment Admin'), findsOneWidget);
    expect(find.text('Apply to list an apartment'), findsOneWidget);
    expect(
      find.textContaining('Shortlet stays require manager confirmation'),
      findsNothing,
    );
    expect(find.text('Search apartments'), findsOneWidget);
    expect(find.text('Shortlet apartments'), findsOneWidget);
    expect(find.text('Land/Properties'), findsOneWidget);
    final howApartmentsWork = find.text('How NaijaRooms works for apartments');
    await tester.ensureVisible(howApartmentsWork);
    await tester.pumpAndSettle();
    expect(howApartmentsWork, findsOneWidget);
    expect(
      find.textContaining('No booking or payment is made through NaijaRooms'),
      findsOneWidget,
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets('discounted hotel room shows both posted and guest rates', (
    tester,
  ) async {
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: _DiscountBookingApi(),
          installPromptDismissed: () => true,
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('View rooms').first);
    await tester.tap(find.text('View rooms').first);
    await tester.pumpAndSettle();

    expect(find.textContaining('50,000 per night'), findsOneWidget);
    expect(find.textContaining('47,500 per night'), findsOneWidget);
    expect(find.text('5% OFF'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('apartment owners can apply through WhatsApp', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    Uri? whatsappUri;
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: _ApartmentFlowApi(),
          apartmentPreview: true,
          whatsappLauncher: (uri) async {
            whatsappUri = uri;
            return true;
          },
        ),
      ),
    );
    await tester.pumpAndSettle();

    final applyButton = find.text('Apply to list an apartment');
    await tester.ensureVisible(applyButton);
    await tester.tap(applyButton);
    await tester.pumpAndSettle();
    expect(find.text('Apply to list a shortlet'), findsOneWidget);

    await tester.enterText(find.byType(TextFormField).at(0), 'Ada Owner');
    await tester.enterText(find.byType(TextFormField).at(1), '+2348123456789');
    await tester.enterText(find.byType(TextFormField).at(2), 'Lekki, Lagos');
    await tester.tap(find.text('Continue to WhatsApp'));
    await tester.pumpAndSettle();

    expect(whatsappUri?.host, 'wa.me');
    expect(whatsappUri?.path, '/2348127499576');
    expect(whatsappUri?.queryParameters['text'], contains('Name: Ada Owner'));
    expect(
      whatsappUri?.queryParameters['text'],
      contains('Phone: +2348123456789'),
    );
    expect(
      whatsappUri?.queryParameters['text'],
      contains('Apartment location: Lekki, Lagos'),
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets('land and properties tab preview includes rent and sale', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(
      const MaterialApp(home: LandPropertiesPreviewPage()),
    );
    await tester.pumpAndSettle();

    expect(find.text('Land and properties'), findsOneWidget);
    expect(find.text('Residential plot'), findsOneWidget);
    expect(find.text('Commercial land'), findsOneWidget);
    expect(find.textContaining('Showing 1–5 of 6 listings'), findsOneWidget);
    expect(find.textContaining('for sale'), findsWidgets);
    expect(find.textContaining('per year'), findsWidgets);
    expect(find.byTooltip('Back to NaijaRooms home'), findsOneWidget);
    await tester.scrollUntilVisible(
      find.byTooltip('Next page'),
      500,
      scrollable: find.byType(Scrollable).first,
    );
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Next page'));
    await tester.pumpAndSettle();
    expect(find.text('Mixed-use property'), findsOneWidget);
    expect(find.text('Residential plot'), findsNothing);
    expect(find.textContaining('Showing 6–6 of 6 listings'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('property preview returns to the previous page', (tester) async {
    final navigatorKey = GlobalKey<NavigatorState>();
    await tester.pumpWidget(
      MaterialApp(navigatorKey: navigatorKey, home: const Text('Rooms home')),
    );

    for (final page in [const LandPropertiesPreviewPage()]) {
      navigatorKey.currentState!.push(
        MaterialPageRoute<void>(builder: (_) => page),
      );
      await tester.pumpAndSettle();
      expect(find.byTooltip('Back to NaijaRooms home'), findsOneWidget);

      await tester.tap(find.byTooltip('Back to NaijaRooms home'));
      await tester.pumpAndSettle();
      expect(find.text('Rooms home'), findsOneWidget);
    }

    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'apartment flow opens WhatsApp with a manual availability request',
    (tester) async {
      tester.view.physicalSize = const Size(390, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);

      Uri? whatsappUri;
      await tester.pumpWidget(
        HotelBookingApp(
          bookingPage: HotelBookingPage(
            api: _ApartmentFlowApi(),
            apartmentPreview: true,
            whatsappLauncher: (uri) async {
              whatsappUri = uri;
              return true;
            },
          ),
        ),
      );
      await tester.pumpAndSettle();
      await tester.ensureVisible(find.text('View apartment').first);
      await tester.tap(find.text('View apartment').first);
      await tester.pumpAndSettle();

      expect(
        find.text('Find your apartment at Serviced city apartment'),
        findsOneWidget,
      );
      expect(find.text('Available apartments'), findsOneWidget);
      expect(find.text('Select this apartment'), findsOneWidget);
      await tester.ensureVisible(find.text('Select this apartment'));
      await tester.tap(find.text('Select this apartment'));
      await tester.pumpAndSettle();

      await tester.enterText(find.byType(TextFormField).at(0), 'Sample Guest');
      await tester.enterText(find.byType(TextFormField).at(1), '08000000000');
      await tester.ensureVisible(find.text('Request availability on WhatsApp'));
      await tester.tap(find.text('Request availability on WhatsApp'));
      await tester.pumpAndSettle();

      expect(whatsappUri?.host, 'wa.me');
      expect(whatsappUri?.path, '/2348012345678');
      expect(whatsappUri?.queryParameters['text'], contains('Sample Guest'));
      expect(whatsappUri?.queryParameters['text'], contains('08000000000'));
      expect(
        whatsappUri?.queryParameters['text'],
        contains('Please confirm availability'),
      );
      expect(find.textContaining('Tap Send there'), findsOneWidget);
      expect(find.text('Apartment booking preview'), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets('rental preview keeps inspection selection local', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(const MaterialApp(home: RentalPreviewPage()));
    await tester.pumpAndSettle();

    expect(
      find.textContaining('MOCKUP — sample listings only'),
      findsOneWidget,
    );
    expect(find.text('Preview inspection'), findsNWidgets(5));
    expect(find.text('no payment was collected'), findsNothing);

    await tester.scrollUntilVisible(
      find.text('Preview inspection').first,
      400,
      scrollable: find.byType(Scrollable).first,
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('Preview inspection').first);
    await tester.pumpAndSettle();
    expect(find.text('Preview an inspection request'), findsOneWidget);

    await tester.tap(find.text('Virtual viewing'));
    await tester.tap(find.text('Continue'));
    await tester.pumpAndSettle();

    expect(find.text('Inspection preview complete'), findsOneWidget);
    expect(find.textContaining('Virtual viewing selected'), findsOneWidget);
    expect(find.textContaining('no request was sent'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('hotel homepage tabs adapt to narrow screens', (tester) async {
    tester.view.physicalSize = const Size(320, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(
      HotelBookingApp(bookingPage: HotelBookingPage(api: _EmptyBookingApi())),
    );
    await tester.pumpAndSettle();

    expect(
      find.text('Your stay. Your choice. All in one place.'),
      findsOneWidget,
    );
    expect(find.text('Find. Compare. Book.'), findsOneWidget);
    expect(
      find.textContaining('land/properties across Nigeria'),
      findsOneWidget,
    );
    expect(find.text('Hotels'), findsOneWidget);
    expect(find.text('Apartment'), findsOneWidget);
    expect(find.text('Homes'), findsOneWidget);
    expect(find.text('Land/Properties'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('homepage event search filters by saved event name', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final api = _BookingFlowApi();
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: api,
          installPromptDismissed: () => true,
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
          notificationPermissionState: () => 'unsupported',
        ),
      ),
    );
    await tester.pumpAndSettle();

    final eventSearch = find.byKey(
      const ValueKey('homepage-event-name-search'),
    );
    await tester.ensureVisible(eventSearch);
    await tester.tap(eventSearch);
    await tester.enterText(eventSearch, 'Test Festival');
    await tester.pumpAndSettle();
    await tester.testTextInput.receiveAction(TextInputAction.search);
    await tester.pumpAndSettle();

    expect(api.lastEventNameFilter, 'Test Festival');
    expect(tester.takeException(), isNull);
  });

  testWidgets('shows live hotel search and empty results state', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(320, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(
      HotelBookingApp(bookingPage: HotelBookingPage(api: _EmptyBookingApi())),
    );
    await tester.pumpAndSettle();

    expect(find.bySemanticsLabel('NaijaRooms'), findsOneWidget);
    expect(find.text('HAIDWARE'), findsNothing);
    expect(
      find.text('Your stay. Your choice. All in one place.'),
      findsOneWidget,
    );
    expect(find.text('Find. Compare. Book.'), findsOneWidget);
    expect(find.text('Search hotels'), findsOneWidget);
    expect(find.text('No hotels match this search'), findsOneWidget);
    final layoutException = tester.takeException();
    expect(layoutException, isNull, reason: '$layoutException');
  });

  testWidgets('hotel cards copy direct share links', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    String? hotelLink;
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: _BookingFlowApi(),
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
          notificationPermissionState: () => 'unsupported',
          copyLinkToClipboard: (link) async => hotelLink = link,
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byTooltip('Share hotel'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Share hotel'));
    await tester.pumpAndSettle();

    final parsedHotelLink = Uri.parse(hotelLink!);
    expect(parsedHotelLink.path, '/');
    expect(parsedHotelLink.queryParameters['hotel'], 'labim-hotel');
    expect(find.text('Hotel link copied. Paste it to share.'), findsOneWidget);
    expect(find.text('Find your room at Labim Hotel and Suite'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('apartment cards copy direct share links', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    String? apartmentLink;
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: _ApartmentFlowApi(),
          apartmentPreview: true,
          copyLinkToClipboard: (link) async => apartmentLink = link,
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byTooltip('Share apartment'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Share apartment'));
    await tester.pumpAndSettle();

    final parsedApartmentLink = Uri.parse(apartmentLink!);
    expect(parsedApartmentLink.path, '/apartment');
    expect(
      parsedApartmentLink.queryParameters['hotel'],
      'serviced-city-apartment',
    );
    expect(
      find.text('Apartment link copied. Paste it to share.'),
      findsOneWidget,
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets('hotel profile slides from advert video to upcoming event', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final api = _BookingFlowApi();
    final eventPageUris = <Uri>[];
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: api,
          eventPageLauncher: (uri) async {
            eventPageUris.add(uri);
            return true;
          },
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(
      find.byKey(const ValueKey('hotel-upcoming-event-labim-hotel')),
      findsOneWidget,
    );
    expect(find.text('Test Festival'), findsOneWidget);
    expect(find.text('1 / 2'), findsOneWidget);
    expect(find.text('Watch hotel advert'), findsNothing);
    final hotelGallery = find.byType(PageView).first;
    await tester.ensureVisible(hotelGallery);
    await tester.drag(hotelGallery, const Offset(-300, 0));
    await tester.pumpAndSettle();
    expect(find.text('2 / 2'), findsOneWidget);

    await tester.ensureVisible(find.text('View rooms'));
    await tester.tap(find.text('View rooms'));
    await tester.pumpAndSettle();

    expect(api.recordedListingViews, [
      {'listing_type': 'hotel', 'slug': 'labim-hotel'},
    ]);
    expect(
      find.text('Find your room at Labim Hotel and Suite'),
      findsOneWidget,
    );
    expect(find.text('Watch hotel advert'), findsOneWidget);
    expect(find.text('1 / 2'), findsNothing);
    expect(
      find.byKey(const ValueKey('hotel-promo-upcoming-events')),
      findsOneWidget,
    );
    await tester.tap(find.byKey(const ValueKey('hotel-promo-upcoming-events')));
    await tester.pumpAndSettle();
    expect(find.text('Test Festival'), findsOneWidget);
    expect(find.text('Live music and local food.'), findsOneWidget);
    expect(
      find.byKey(const ValueKey('hotel-promo-event-event-1')),
      findsOneWidget,
    );
    await tester.tap(find.text('Read more about this event'));
    await tester.pumpAndSettle();
    expect(eventPageUris, [Uri.parse('https://example.com/festival')]);
    await tester.tap(find.byKey(const ValueKey('hotel-promo-video')));
    await tester.pumpAndSettle();
    expect(find.text('Watch hotel advert'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('hotel profile keeps event navigation visible when empty', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: _NoHotelEventsApi(),
          installPromptDismissed: () => true,
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
          notificationPermissionState: () => 'unsupported',
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('View rooms'));
    await tester.tap(find.text('View rooms'));
    await tester.pumpAndSettle();

    expect(find.text('Watch hotel advert'), findsOneWidget);
    expect(
      find.byKey(const ValueKey('hotel-promo-upcoming-events')),
      findsOneWidget,
    );
    await tester.ensureVisible(
      find.byKey(const ValueKey('hotel-promo-upcoming-events')),
    );
    await tester.tap(find.byKey(const ValueKey('hotel-promo-upcoming-events')));
    await tester.pumpAndSettle();
    expect(find.text('No upcoming events'), findsOneWidget);
    expect(find.byKey(const ValueKey('hotel-promo-video')), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('opening an apartment profile records apartment traffic', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final api = _ApartmentFlowApi();
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(api: api, apartmentPreview: true),
      ),
    );
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('View apartment'));
    await tester.tap(find.text('View apartment'));
    await tester.pumpAndSettle();

    expect(api.recordedListingViews, [
      {'listing_type': 'apartment', 'slug': 'serviced-city-apartment'},
    ]);
    expect(tester.takeException(), isNull);
  });

  testWidgets('room cards show video first and paginate five rooms at a time', (
    tester,
  ) async {
    final previousPlatform = VideoPlayerPlatform.instance;
    final platform = _TestVideoPlayerPlatform();
    VideoPlayerPlatform.instance = platform;
    addTearDown(() async {
      VideoPlayerPlatform.instance = previousPlatform;
      await platform.disposeStreams();
    });

    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: _ManyRoomsBookingApi(),
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('View rooms'));
    await tester.tap(find.text('View rooms'));
    await tester.pumpAndSettle();

    expect(platform.playerCount, 1);
    expect(platform.seekPositions, [const Duration(milliseconds: 100)]);
    expect(platform.playCount, 0);
    await tester.ensureVisible(find.text('Video'));
    expect(find.byType(VideoPlayer), findsOneWidget);
    expect(find.text('Standard · Room 101'), findsOneWidget);
    expect(find.text('Standard · Room 105'), findsOneWidget);
    expect(find.text('Standard · Room 106'), findsNothing);
    expect(find.text('Showing 1–5 of 12 rooms'), findsOneWidget);
    expect(find.text('1'), findsOneWidget);
    expect(find.text('2'), findsOneWidget);
    expect(find.text('3'), findsOneWidget);

    final firstRoomCard = find
        .ancestor(
          of: find.text('Standard · Room 101'),
          matching: find.byType(Material),
        )
        .first;
    expect(
      find.descendant(of: firstRoomCard, matching: find.text('Video')),
      findsOneWidget,
    );
    final firstRoomGallery = find.descendant(
      of: firstRoomCard,
      matching: find.byType(PageView),
    );
    await tester.drag(firstRoomGallery, const Offset(-260, 0));
    await tester.pumpAndSettle();
    expect(
      find.descendant(of: firstRoomCard, matching: find.text('Photo')),
      findsOneWidget,
    );

    await tester.ensureVisible(find.text('2'));
    await tester.tap(find.text('2'));
    await tester.pumpAndSettle();
    expect(find.text('Standard · Room 106'), findsOneWidget);
    expect(find.text('Standard · Room 110'), findsOneWidget);
    expect(find.text('Standard · Room 105'), findsNothing);
    expect(find.text('Showing 6–10 of 12 rooms'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('room type tabs show every available room in its category', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: _RoomCategoriesBookingApi(),
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('View rooms'));
    await tester.tap(find.text('View rooms'));
    await tester.pumpAndSettle();

    expect(find.text('All rooms (9)'), findsOneWidget);
    expect(find.text('Standard (7)'), findsOneWidget);
    expect(find.text('Executive (2)'), findsOneWidget);
    expect(find.text('Showing 1–5 of 9 rooms'), findsOneWidget);

    await tester.ensureVisible(find.text('Standard (7)'));
    await tester.tap(find.text('Standard (7)'));
    await tester.pumpAndSettle();
    expect(find.text('Standard · Room 101'), findsOneWidget);
    expect(find.text('Standard · Room 105'), findsOneWidget);
    expect(find.text('Executive · Room 201'), findsNothing);
    expect(find.text('Showing 1–5 of 7 rooms'), findsOneWidget);

    await tester.ensureVisible(find.text('2'));
    await tester.tap(find.text('2'));
    await tester.pumpAndSettle();
    expect(find.text('Standard · Room 106'), findsOneWidget);
    expect(find.text('Standard · Room 107'), findsOneWidget);
    expect(find.text('Executive · Room 201'), findsNothing);

    await tester.ensureVisible(find.text('Executive (2)'));
    await tester.tap(find.text('Executive (2)'));
    await tester.pumpAndSettle();
    expect(find.text('Executive · Room 201'), findsOneWidget);
    expect(find.text('Executive · Room 202'), findsOneWidget);
    expect(find.text('Standard · Room 101'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('full-screen room video opens without waiting on orientation', (
    tester,
  ) async {
    final previousPlatform = VideoPlayerPlatform.instance;
    final platform = _TestVideoPlayerPlatform();
    VideoPlayerPlatform.instance = platform;
    addTearDown(() async {
      VideoPlayerPlatform.instance = previousPlatform;
      await platform.disposeStreams();
    });

    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: _ManyRoomsBookingApi(),
          installPromptDismissed: () => true,
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('View rooms'));
    await tester.tap(find.text('View rooms'));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('Video'));
    await tester.tap(find.byIcon(Icons.play_arrow).first);
    await tester.pumpAndSettle();
    await tester.ensureVisible(
      find.byTooltip('Open room video full screen in landscape').first,
    );
    await tester.tap(
      find.byTooltip('Open room video full screen in landscape').first,
    );
    await tester.pumpAndSettle();

    expect(find.byTooltip('Close full-screen video'), findsOneWidget);
    expect(
      find.text('Rotate your device to landscape for the best view.'),
      findsOneWidget,
    );
    await tester.tap(find.byTooltip('Play room video'));
    await tester.pumpAndSettle();
    expect(find.byTooltip('Pause room video'), findsOneWidget);
    await tester.tap(find.byTooltip('Pause room video'));
    await tester.pumpAndSettle();
    expect(find.byTooltip('Play room video'), findsOneWidget);
    expect(tester.takeException(), isNull);

    await tester.tap(find.byTooltip('Close full-screen video'));
    await tester.pumpAndSettle();
  });

  testWidgets('shortlet apartment video uses fullscreen landscape player', (
    tester,
  ) async {
    final previousPlatform = VideoPlayerPlatform.instance;
    final platform = _TestVideoPlayerPlatform();
    VideoPlayerPlatform.instance = platform;
    addTearDown(() async {
      VideoPlayerPlatform.instance = previousPlatform;
      await platform.disposeStreams();
    });

    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: _ApartmentFlowApi(),
          apartmentPreview: true,
          installPromptDismissed: () => true,
          installPromptPlatform: () => 'android',
          isRunningAsInstalledApp: () => true,
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('View apartment').first);
    await tester.tap(find.text('View apartment').first);
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('Video').first);
    await tester.tap(find.byIcon(Icons.play_arrow).first);
    await tester.pumpAndSettle();
    await tester.ensureVisible(
      find.byTooltip('Open apartment video full screen in landscape').first,
    );
    await tester.tap(
      find.byTooltip('Open apartment video full screen in landscape').first,
    );
    await tester.pumpAndSettle();

    expect(find.byTooltip('Close full-screen video'), findsOneWidget);
    expect(find.byTooltip('Pause apartment video'), findsOneWidget);
    expect(
      find.text('Rotate your device to landscape for the best view.'),
      findsOneWidget,
    );
    expect(tester.takeException(), isNull);

    await tester.tap(find.byTooltip('Close full-screen video'));
    await tester.pumpAndSettle();
  });

  testWidgets('home screen setup guide stays dismissed after Got it', (
    tester,
  ) async {
    var installPromptDismissed = false;
    final api = _BookingFlowApi();
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: api,
          installPromptDismissed: () => installPromptDismissed,
          installPromptDismiss: () => installPromptDismissed = true,
          installPromptPlatform: () => 'android',
          notificationPermissionState: () => 'unsupported',
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('Add NaijaRooms to your Home Screen'), findsOneWidget);
    expect(find.text('Install with Google Chrome'), findsOneWidget);
    expect(find.text('Got it'), findsOneWidget);
    await tester.tap(find.text('Got it'));
    await tester.pumpAndSettle();
    expect(installPromptDismissed, isTrue);

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: _BookingFlowApi(),
          installPromptDismissed: () => installPromptDismissed,
          installPromptDismiss: () => installPromptDismissed = true,
          installPromptPlatform: () => 'android',
          notificationPermissionState: () => 'unsupported',
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('Add NaijaRooms to your Home Screen'), findsNothing);
  });

  testWidgets('iPhone Home Screen guide comes before notification settings', (
    tester,
  ) async {
    var isInstalled = false;
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: _BookingFlowApi(),
          installPromptDismissed: () => false,
          installPromptDismiss: () {},
          installPromptPlatform: () => 'apple',
          isRunningAsInstalledApp: () => isInstalled,
          notificationPermissionState: () => 'default',
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('Add NaijaRooms to your Home Screen'), findsOneWidget);
    expect(find.text('Use Safari on your iPhone or iPad'), findsOneWidget);
    expect(find.text('Notification settings'), findsNothing);
    await tester.tap(find.text('Got it'));
    await tester.pumpAndSettle();

    isInstalled = true;
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pumpWidget(
      HotelBookingApp(
        bookingPage: HotelBookingPage(
          api: _BookingFlowApi(),
          installPromptDismissed: () => true,
          installPromptDismiss: () {},
          installPromptPlatform: () => 'apple',
          isRunningAsInstalledApp: () => isInstalled,
          notificationPermissionState: () => 'default',
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('Notification settings'), findsOneWidget);
    expect(find.text('Allow notifications'), findsOneWidget);
    expect(find.text('Add NaijaRooms to your Home Screen'), findsNothing);
  });

  testWidgets(
    'booking opens Paystack and waits for payment and Reception approval',
    (tester) async {
      tester.view.physicalSize = const Size(360, 800);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);

      var installPromptDismissed = false;
      var whatsappLaunchCount = 0;
      final launchedUris = <Uri>[];
      final api = _BookingFlowApi();
      await tester.pumpWidget(
        HotelBookingApp(
          bookingPage: HotelBookingPage(
            api: api,
            whatsappLauncher: (uri) async {
              whatsappLaunchCount++;
              launchedUris.add(uri);
              return true;
            },
            pushSubscriptionCreator: (_) async =>
                '{"endpoint":"https://push.example.test/subscription",'
                '"keys":{"p256dh":"public-key","auth":"auth-key"}}',
            installPromptDismissed: () => installPromptDismissed,
            installPromptDismiss: () => installPromptDismissed = true,
            installPromptPlatform: () => 'android',
            notificationPermissionState: () => 'default',
          ),
        ),
      );
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      expect(find.text('Notification settings'), findsOneWidget);
      expect(find.text('Add NaijaRooms to your Home Screen'), findsNothing);
      expect(find.text('Allow notifications'), findsOneWidget);
      await tester.tap(find.text('Not now'));
      await tester.pumpAndSettle();
      expect(find.text('Notification settings'), findsNothing);
      expect(find.text('Add NaijaRooms to your Home Screen'), findsOneWidget);
      expect(find.text('Install with Google Chrome'), findsOneWidget);
      expect(find.text('Allow notifications'), findsNothing);
      await tester.tap(find.text('Got it'));
      await tester.pumpAndSettle();
      expect(find.text('Add NaijaRooms to your Home Screen'), findsNothing);
      expect(installPromptDismissed, isTrue);
      await tester.ensureVisible(find.text('View rooms'));
      expect(find.text('A quiet city hotel with breakfast.'), findsOneWidget);
      expect(find.text('Watch hotel advert'), findsNothing);
      expect(find.text('1 / 2'), findsOneWidget);
      await tester.tap(find.text('View rooms'));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);

      expect(find.text('Watch hotel advert'), findsOneWidget);
      expect(
        find.text('Find your room at Labim Hotel and Suite'),
        findsOneWidget,
      );
      expect(find.textContaining('12 Palm Avenue, Abuja, FCT'), findsOneWidget);
      expect(find.text('Available rooms'), findsOneWidget);
      expect(find.text('Guest details'), findsNothing);
      expect(find.text('Select this room'), findsOneWidget);
      await tester.ensureVisible(find.text('Select this room'));
      expect(tester.takeException(), isNull);
      await tester.tap(find.text('Select this room'));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      expect(find.text('Guest details'), findsOneWidget);
      expect(find.byType(Dialog), findsOneWidget);

      await tester.enterText(find.byType(TextFormField).at(0), 'Guest Name');
      await tester.enterText(
        find.byType(TextFormField).at(1),
        'guest@example.com',
      );
      await tester.enterText(find.byType(TextFormField).at(2), '08000000000');
      expect(tester.takeException(), isNull);
      await tester.ensureVisible(
        find.text('Request booking and pay with Paystack'),
      );
      final pendingBooking = Completer<BookingConfirmation>();
      api.bookingCompleter = pendingBooking;
      await tester.tap(find.text('Request booking and pay with Paystack'));
      await tester.pump();
      expect(find.text('Submitting booking request…'), findsOneWidget);
      pendingBooking.completeError(
        const BookingApiException('That room is no longer available.'),
      );
      await tester.pumpAndSettle();
      expect(
        find.descendant(
          of: find.byType(Dialog),
          matching: find.text('That room is no longer available.'),
        ),
        findsOneWidget,
      );
      expect(tester.takeException(), isNull);

      api.bookingCompleter = null;
      await tester.tap(find.text('Request booking and pay with Paystack'));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);

      expect(whatsappLaunchCount, 1);
      expect(launchedUris.first.host, 'checkout.paystack.com');
      expect(find.text('Please wait for your booking receipt'), findsOneWidget);
      expect(
        find.text('Awaiting Paystack payment confirmation'),
        findsOneWidget,
      );
      expect(find.text('Booking notifications'), findsOneWidget);
      expect(api.savedPushToken, isNull);
      expect(
        find.textContaining('waiting for Paystack to verify your payment'),
        findsOneWidget,
      );
      api.paymentReceived = true;
      await tester.pump(const Duration(seconds: 15));
      await tester.pumpAndSettle();
      expect(
        find.textContaining('Your Paystack payment is confirmed'),
        findsOneWidget,
      );
      expect(find.text('Payment received'), findsOneWidget);
      expect(
        find.text('Send booking confirmation to Controller on WhatsApp'),
        findsOneWidget,
      );
      await tester.ensureVisible(
        find.text('Send booking confirmation to Controller on WhatsApp'),
      );
      await tester.tap(
        find.text('Send booking confirmation to Controller on WhatsApp'),
      );
      await tester.pumpAndSettle();
      expect(whatsappLaunchCount, 2);
      expect(launchedUris.last.host, 'wa.me');
      expect(
        find.text('Enable notifications for this booking'),
        findsOneWidget,
      );
      await tester.ensureVisible(
        find.text('Enable notifications for this booking'),
      );
      await tester.tap(find.text('Enable notifications for this booking'));
      await tester.pumpAndSettle();
      expect(
        find.textContaining(
          'Notifications are enabled for this booking. You will be alerted',
        ),
        findsOneWidget,
      );
      expect(api.savedPushToken, 'signed-push-token');
      expect(api.savedPushSubscription, contains('"endpoint"'));
      expect(find.text('Payment received'), findsOneWidget);
      api.bookingApproved = true;
      await tester.pump(const Duration(seconds: 15));
      await tester.pumpAndSettle();
      expect(find.text('Your booking is confirmed'), findsOneWidget);
      expect(find.text('Waiting for Reception approval'), findsNothing);
      expect(find.text('View booking receipt'), findsOneWidget);
      expect(
        find.textContaining(
          'Reception approved your booking and a notification was sent to this device.',
        ),
        findsOneWidget,
      );
      expect(
        find.text('Send booking confirmation to Controller on WhatsApp'),
        findsNothing,
      );
      expect(tester.takeException(), isNull);
    },
  );
}

Future<void> _verifyCatalogPagination(
  WidgetTester tester, {
  required bool apartment,
}) async {
  tester.view.physicalSize = const Size(390, 844);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);

  final itemType = apartment ? 'Apartment' : 'Hotel';
  final itemLabel = apartment ? 'apartments' : 'hotels';
  await tester.pumpWidget(
    HotelBookingApp(
      bookingPage: HotelBookingPage(
        api: _TenHotelsApi(apartment: apartment),
        apartmentPreview: apartment,
        installPromptDismissed: () => true,
        installPromptPlatform: () => 'android',
        isRunningAsInstalledApp: () => true,
        notificationPermissionState: () => 'unsupported',
      ),
    ),
  );
  await tester.pumpAndSettle();

  final scrollable = find.byType(Scrollable).first;
  await tester.scrollUntilVisible(
    find.byTooltip('Next page'),
    500,
    scrollable: scrollable,
  );
  await tester.ensureVisible(find.byTooltip('Next page'));
  await tester.pumpAndSettle();
  expect(find.text('Showing 1–5 of 10 $itemLabel'), findsOneWidget);
  expect(find.text('$itemType listing 6'), findsNothing);

  await tester.tap(find.byTooltip('Next page'));
  await tester.pumpAndSettle();
  await tester.ensureVisible(find.text('$itemType listing 6'));
  await tester.pumpAndSettle();
  expect(find.text('$itemType listing 6'), findsOneWidget);
  expect(find.text('$itemType listing 1'), findsNothing);

  await tester.scrollUntilVisible(
    find.byTooltip('Next page'),
    500,
    scrollable: scrollable,
  );
  await tester.ensureVisible(find.byTooltip('Next page'));
  await tester.pumpAndSettle();
  expect(find.text('Showing 6–10 of 10 $itemLabel'), findsOneWidget);
  expect(tester.takeException(), isNull);
}

Future<void> _verifySinglePageCatalog(
  WidgetTester tester, {
  required bool apartment,
}) async {
  tester.view.physicalSize = const Size(390, 844);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);

  final itemType = apartment ? 'Apartment' : 'Hotel';
  final itemLabel = apartment ? 'apartments' : 'hotels';
  await tester.pumpWidget(
    HotelBookingApp(
      bookingPage: HotelBookingPage(
        api: _TenHotelsApi(apartment: apartment, count: 4),
        apartmentPreview: apartment,
        installPromptDismissed: () => true,
        installPromptPlatform: () => 'android',
        isRunningAsInstalledApp: () => true,
        notificationPermissionState: () => 'unsupported',
      ),
    ),
  );
  await tester.pumpAndSettle();

  await tester.scrollUntilVisible(
    find.text('Showing 1–4 of 4 $itemLabel'),
    500,
    scrollable: find.byType(Scrollable).first,
  );
  expect(find.text('Showing 1–4 of 4 $itemLabel'), findsOneWidget);
  expect(find.text('1'), findsOneWidget);
  expect(find.byTooltip('Previous page'), findsOneWidget);
  expect(find.byTooltip('Next page'), findsOneWidget);
  expect(tester.takeException(), isNull, reason: '$itemType results');
}
